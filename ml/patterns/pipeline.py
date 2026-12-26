"""Log lines in, a deterministic verdict for every pattern out.

  1. mask each line (mask.py)
  2. Drain3, one fresh miner per service and level, turns the masked lines into templates
  3. each (service, level, template) gets a key, a hash of those three
  4. keys this account has seen before are "known"
  5. the rest are embedded and compared with the account's known templates of
     the same service and level (pgvector). At or above VARIANT_THRESHOLD the
     nearest one, it is a "variant"; below, it is "new"
  6. in "learn" mode nothing is judged: every unseen template is stored

The same request against the same stored memory gives a byte-identical
response: no clocks, sorted lists, rounded numbers, and the settings it was
made with in "versions". "fingerprint" is a hash of everything else.
"""
import hashlib
import json
from importlib.metadata import version

from drain3 import TemplateMiner
from drain3.template_miner_config import TemplateMinerConfig

import encoder
import settings
import store
from mask import MASK_VERSION, mask

SCHEMA = "rg.patterns/v1"
SAMPLE_CHARS = 300
VERDICT_ORDER = {"new": 0, "variant": 1, "learned": 2, "known": 3}


def versions() -> dict:
    return {
        "service": settings.SERVICE_VERSION,
        "mask": MASK_VERSION,
        "drain3": version("drain3"),
        "drain_sim_th": settings.DRAIN_SIM_TH,
        "drain_depth": settings.DRAIN_DEPTH,
        "encoder": settings.ENCODER_MODEL,
        "encoder_runtime": "fastembed " + version("fastembed") + " / onnxruntime " + version("onnxruntime"),
        "dim": settings.EMBED_DIM,
        "variant_threshold": settings.VARIANT_THRESHOLD,
        "compare_within": "org_id, project, service, level",
    }


def new_miner() -> TemplateMiner:
    config = TemplateMinerConfig()
    config.drain_sim_th = settings.DRAIN_SIM_TH
    config.drain_depth = settings.DRAIN_DEPTH
    # Numbers are handled by mask.py. Letting Drain3 treat every token with a
    # digit as a variable would turn "500" and "200" into the same thing.
    config.parametrize_numeric_tokens = False
    config.profiling_enabled = False
    return TemplateMiner(config=config)


def pattern_key(service: str, level: str, template: str) -> str:
    return hashlib.sha256(f"{service}\x1f{level}\x1f{template}".encode()).hexdigest()[:20]


def templates(rows: list[dict]) -> list[dict]:
    """Group the lines into patterns: one per (service, level, template)."""
    # One miner per service and level: Drain3 merges lines that differ by a
    # word or two, and an error line must never be merged into an info one.
    groups: dict[tuple, list[dict]] = {}
    for r in rows:
        groups.setdefault((r["service"], r["level"]), []).append(r)

    patterns: dict[str, dict] = {}
    for service, level in sorted(groups):
        miner = new_miner()
        placed = []
        for r in groups[(service, level)]:
            result = miner.add_log_message(mask(r["message"]))
            placed.append((result["cluster_id"], r))
        # A cluster's template can widen as later lines arrive, so read each
        # one's final template only after every line is in.
        final = {c.cluster_id: c.get_template() for c in miner.drain.clusters}
        for cluster_id, r in placed:
            template = final[cluster_id]
            key = pattern_key(service, r["level"], template)
            p = patterns.get(key)
            if p is None:
                p = patterns[key] = {"key": key, "service": service, "level": r["level"],
                                     "template": template, "count": 0,
                                     "sample": r["message"][:SAMPLE_CHARS]}
            p["count"] += 1
    return list(patterns.values())


def run(request: dict, rows: list[dict]) -> dict:
    org_id = request["org_id"]
    project = request.get("project") or "default"
    mode = request.get("mode") or "check"
    remember = request.get("remember", True)

    patterns = templates(rows)
    with store.connect() as conn:
        known_before = store.count(conn, org_id, project)
        known = store.known_keys(conn, org_id, project, [p["key"] for p in patterns])

        unseen = [p for p in patterns if p["key"] not in known]
        vectors = dict(zip([p["key"] for p in unseen], encoder.embed([p["template"] for p in unseen])))

        # Judge every unseen one against memory as it was before this request,
        # so the order inside the request cannot change any verdict.
        for p in sorted(patterns, key=lambda p: p["key"]):
            if p["key"] in known:
                p["verdict"] = "known"
                p["similarity"] = 1.0
                p["nearest"] = None
                continue
            if mode == "learn":
                p["verdict"] = "learned"
                p["similarity"] = None
                p["nearest"] = None
                continue
            near = store.nearest(conn, org_id, project, p["service"], p["level"], vectors[p["key"]])
            if near is None:
                p["verdict"] = "new"
                p["similarity"] = 0.0
                p["nearest"] = None
            else:
                p["similarity"] = near["similarity"]
                p["nearest"] = {"key": near["key"], "template": near["template"]}
                p["verdict"] = "variant" if near["similarity"] >= settings.VARIANT_THRESHOLD else "new"

        if remember:
            store.touch(conn, org_id, project, {p["key"]: p["count"] for p in patterns if p["key"] in known})
            for p in unseen:
                variant_of = p["nearest"]["key"] if p["verdict"] == "variant" else ""
                store.add(conn, org_id, project, p, vectors[p["key"]], variant_of)

    patterns.sort(key=lambda p: (VERDICT_ORDER[p["verdict"]], p["service"], p["level"], -p["count"], p["key"]))
    summary = {v: sum(1 for p in patterns if p["verdict"] == v) for v in ("new", "variant", "learned", "known")}
    summary["templates"] = len(patterns)
    body = {
        "schema": SCHEMA,
        "request": {"org_id": org_id, "project": project, "mode": mode, "remember": remember,
                    "source": (request.get("source") or {}).get("type"),
                    "window": request.get("window")},
        "versions": versions(),
        "input": {"lines": len(rows), "services": len({r["service"] for r in rows})},
        "memory_before": known_before,
        "summary": summary,
        "patterns": patterns,
    }
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    body["fingerprint"] = "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()
    return body
