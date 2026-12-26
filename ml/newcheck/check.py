"""Learn or check one window of an account's logs.

Per unique (service, level, template) in the window:
  exact match in the store           -> its verdict (seen, or new from the cache)
  nearest stored >= threshold + band -> the nearest one's verdict
  nearest stored <  threshold - band -> new (nothing close)
  otherwise                          -> Claude, shown the nearest seen templates
Lines are masked first (regex/sre_mask.py), so a template is the masked line.
One Claude call per unsure template per request, never per log line.
"""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

import claude
import config
import store
from matchers import THRESHOLDS, scores
from sre_mask import MASK_VERSION, mask


def group(rows):
    """Unique templates in the window, with line counts and one example."""
    out = {}
    for r in rows:
        t = mask(r["message"])
        if not t:
            continue
        k = (r.get("service") or "unknown", r.get("level") or "info", t)
        if k not in out:
            out[k] = {"service": k[0], "level": k[1], "template": t, "example": r["message"][:400], "lines": 0}
        out[k]["lines"] += 1
    return [out[k] for k in sorted(out)]


def settings():
    return {"matcher": config.MATCHER, "threshold": THRESHOLDS[config.MATCHER], "band": config.BAND,
            "claude_model": config.CLAUDE_MODEL, "neighbours": config.NEIGHBOURS,
            "max_claude_calls": config.MAX_CLAUDE_CALLS, "new_ttl_hours": config.NEW_TTL_HOURS,
            "mask_version": MASK_VERSION, "service_version": config.SERVICE_VERSION}


def learn(body, rows):
    org, project = body["org_id"], body.get("project") or "default"
    now = store.now()
    templates = group(rows)
    with store.connect() as conn:
        added = 0
        for t in templates:
            key = (org, project, t["service"], t["level"])
            if store.exact(conn, key, t["template"]):
                store.touch(conn, key, t["template"], t["lines"], now)
            else:
                store.save(conn, key, t["template"], "seen", "learn", None, None, t["lines"], now)
                added += 1
        totals = store.count(conn, org, project)
    return {"mode": "learn", "settings": settings(), "window": body.get("window"),
            "summary": {"lines": len(rows), "templates": len(templates), "added": added, "stored": totals}}


def check(body, rows):
    org, project = body["org_id"], body.get("project") or "default"
    now = store.now()
    threshold = THRESHOLDS[config.MATCHER]
    templates = group(rows)
    paths = defaultdict(int)
    unsure = []
    with store.connect() as conn:
        expired = store.expire(conn, org, project, now)
        for t in templates:
            key = (org, project, t["service"], t["level"])
            t["score"], t["nearest"], t["claude"] = None, None, None
            hit = store.exact(conn, key, t["template"])
            if hit:
                t["verdict"] = hit[0]
                t["path"] = "exact_" + hit[0]
                store.touch(conn, key, t["template"], t["lines"], now)
                continue
            near = store.nearest(conn, key, t["template"])
            if near:
                s = scores(config.MATCHER, t["template"], [n[0] for n in near])
                i = max(range(len(s)), key=lambda j: (s[j], -j))
                t["score"], t["nearest"] = round(s[i], 4), near[i][0]
                best_verdict = near[i][1]

            if not near or t["score"] < threshold - config.BAND:
                t["verdict"], t["path"] = "new", "algorithm_nothing_close"
            elif t["score"] >= threshold + config.BAND:
                t["verdict"], t["path"] = best_verdict, "algorithm_close_to_" + best_verdict
            else:
                # Unsure. Claude is shown the nearest *seen* templates; if
                # only new-cache rows are near, there is nothing to compare.
                known = [n[0] for n in store.nearest(conn, key, t["template"], only_seen=True)]
                if not known:
                    t["verdict"], t["path"] = "new", "nothing_seen_to_compare"
                elif len(unsure) >= config.MAX_CLAUDE_CALLS:
                    t["verdict"], t["path"] = "new", "unsure_no_budget"
                else:
                    t["known"] = known
                    unsure.append(t)
                    continue
            store.save(conn, key, t["template"], t["verdict"], t["path"], t["score"], t["nearest"], t["lines"], now)

        # The unsure ones, in parallel. One call per template.
        with ThreadPoolExecutor(config.CLAUDE_WORKERS) as pool:
            calls = list(pool.map(lambda t: claude.ask(t["service"], t["level"], t.pop("known"), t["template"]), unsure))
        for t, call in zip(unsure, calls):
            t["claude"] = call
            t["verdict"] = "seen" if call["answer"] == "KNOWN" else "new"
            t["path"] = "claude_" + t["verdict"] if call["answer"] else "claude_failed_new"
            key = (org, project, t["service"], t["level"])
            store.save(conn, key, t["template"], t["verdict"], t["path"], t["score"], t["nearest"], t["lines"], now)
        totals = store.count(conn, org, project)

    for t in templates:
        paths[t["path"]] += 1
    calls = [t["claude"] for t in templates if t["claude"]]
    templates.sort(key=lambda t: (t["verdict"] != "new", -t["lines"], t["service"], t["template"]))
    return {
        "mode": "check",
        "settings": settings(),
        "window": body.get("window"),
        "summary": {
            "lines": len(rows),
            "templates": len(templates),
            "seen": sum(t["verdict"] == "seen" for t in templates),
            "new": sum(t["verdict"] == "new" for t in templates),
            "new_lines": sum(t["lines"] for t in templates if t["verdict"] == "new"),
            "paths": dict(sorted(paths.items())),
            "claude_calls": len(calls),
            "claude_tokens_in": sum(c.get("tokens_in", 0) for c in calls),
            "claude_tokens_out": sum(c.get("tokens_out", 0) for c in calls),
            "claude_cost_usd": round(sum(c.get("cost_usd", 0) for c in calls), 6),
            "expired_to_seen": expired,
            "stored": totals,
        },
        "templates": templates,
    }
