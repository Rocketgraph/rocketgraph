"""80/20 split, each algorithm asks Claude only when it is unsure.

Same data as split_eval.py: per loghub system the first 80% of lines are the
database, the last 20% are incoming; truth is whether the line's labelled
event exists in the database. Positive = NEW.

Every algorithm, per incoming line:
  exact masked-template match       -> KNOWN, no call
  best score >= threshold + band     -> KNOWN, no call
  best score <  threshold - band     -> NEW,   no call
  otherwise (unsure)                 -> ask Claude, showing that algorithm's
                                        own 20 nearest known templates
Drain3 has no score: it is unsure when it disagrees with the exact match,
and shows Claude the known templates in the cluster it matched (up to 20).

One call per unique (algorithm, system, template); answers are cached in
llm_cache_<model>.jsonl, so the same question is never paid twice.

    ANTHROPIC_API_KEY=... .venv/bin/python split_gate.py [model]
"""
import csv
import os
from collections import defaultdict

import numpy as np
from drain3 import TemplateMiner
from drain3.template_miner_config import TemplateMinerConfig

import llm_judge as J
from matchers import THRESHOLDS, embed, scores, _vectors
from split_eval import PROMPT
from sre_mask import mask

ROOT = J.ROOT
SPLIT = 0.8
K = 20
BANDS = (0.05, 0.10, 0.20)
METHODS = J.METHODS


def miner():
    cfg = TemplateMinerConfig()
    cfg.drain_sim_th = 0.5
    cfg.drain_depth = 4
    cfg.parametrize_numeric_tokens = False
    return TemplateMiner(config=cfg)


def ranked(m, t, pool, pool_vecs):
    """Scores of t against every known template, by algorithm m."""
    if m == "encoder":
        return pool_vecs @ _vectors[t]
    return np.array(scores(m, t, pool))


def build():
    names = sorted(d for d in os.listdir(ROOT) if os.path.isfile(os.path.join(ROOT, d, f"{d}_2k.log_structured.csv")))
    lines = []
    for name in names:
        with open(os.path.join(ROOT, name, f"{name}_2k.log_structured.csv"), newline="", errors="replace") as f:
            rows = list(csv.DictReader(f))
        cut = int(len(rows) * SPLIT)
        train, test = rows[:cut], rows[cut:]
        known_events = {r["EventId"] for r in train}

        tm = miner()
        cluster_members = defaultdict(set)
        db = set()
        for r in train:
            t = mask(r["Content"])
            db.add(t)
            cluster_members[tm.add_log_message(r["Content"])["cluster_id"]].add(t)
        pool = sorted(db)
        embed(pool)
        pool_vecs = np.stack([_vectors[t] for t in pool])

        seen = {}
        for r in test:
            t = mask(r["Content"])
            it = {"system": name, "t": t, "want": "KNOWN" if r["EventId"] in known_events else "NEW",
                  "exact": t in db}
            hit = tm.match(r["Content"])
            it["drain"] = sorted(cluster_members[hit.cluster_id])[:K] if hit else None
            if not it["exact"]:
                if t not in seen:
                    embed([t])
                    info = {}
                    for m in METHODS:
                        s = ranked(m, t, pool, pool_vecs)
                        top = np.argsort(-s)[:K]
                        info[m] = (float(s.max()), [pool[i] for i in top])
                    seen[t] = info
                it["m"] = seen[t]
            lines.append(it)
    return lines


def prompt(system, known, t):
    listing = "\n".join(f"  - {k}" for k in known)
    return PROMPT.format(system=system, known=listing, line=t)


def decide(it, m, band, ask):
    """Verdict and whether Claude was asked, for algorithm m."""
    if m == "drain3":
        drain_known = it["drain"] is not None
        if it["exact"] and drain_known:
            return "KNOWN", None
        if not it["exact"] and not drain_known:
            return "NEW", None
        known = it["drain"] or []
        return ask(m, it, known), (m, it["system"], it["t"])
    if it["exact"]:
        return "KNOWN", None
    s, top = it["m"][m]
    t = THRESHOLDS[m]
    if s >= t + band:
        return "KNOWN", None
    if s < t - band:
        return "NEW", None
    return ask(m, it, top), (m, it["system"], it["t"])


def main():
    lines = build()
    print(f"{len(lines)} incoming lines, {sum(i['want'] == 'NEW' for i in lines)} truly new; "
          f"{sum(i['exact'] for i in lines)} exact template matches\n", flush=True)

    # Collect every question first, so they run in parallel.
    jobs = {}

    def collect(m, it, known):
        key = f"gate|{m}|{it['system']}|{it['t']}"
        jobs.setdefault(key, (key, prompt(it["system"], known, it["t"]), ("KNOWN", "NEW")))
        return "KNOWN"

    for band in BANDS:
        for m in ["drain3"] + METHODS:
            for it in lines:
                decide(it, m, band, collect)
    todo = [j for k, j in jobs.items() if k not in J.cache]
    print(f"asking {J.MODEL}: {len(jobs)} distinct questions, {len(todo)} not cached yet ...", flush=True)
    J.ask_all(todo)

    def answer(m, it, known):
        return J.cache[f"gate|{m}|{it['system']}|{it['t']}"]["answer"]

    # Pure Claude, from split_eval.py's cached answers (shared encoder + n-gram neighbours).
    pure = [0, 0, set()]
    for it in lines:
        if it["exact"]:
            continue
        key = f"split|{it['system']}|{it['t']}"
        v = J.cache[key]["answer"] if key in J.cache else None
        pure[2].add(key)
        pure[0] += v == "NEW" and it["want"] == "KNOWN"
        pure[1] += v == "KNOWN" and it["want"] == "NEW"

    n = len(lines)
    head = f"{'algorithm':12}{'calls':>7}{'false alarms':>14}{'missed new':>12}{'accuracy':>10}"
    print(f"\nPURE CLAUDE (every unmatched template asked): calls {len(pure[2])}, "
          f"false alarms {pure[0]}, missed {pure[1]}, accuracy {(n - pure[0] - pure[1]) / n:.4f}")
    print("\nALGORITHM ALONE (no Claude)\n")
    print(head)
    for m in METHODS:
        fp = sum(not it["exact"] and it["m"][m][0] < THRESHOLDS[m] and it["want"] == "KNOWN" for it in lines)
        fn = sum(not it["exact"] and it["m"][m][0] >= THRESHOLDS[m] and it["want"] == "NEW" for it in lines)
        print(f"{m:12}{0:>7}{fp:>14}{fn:>12}{(n - fp - fn) / n:>10.4f}")
    for band in BANDS:
        print(f"\nALGORITHM + CLAUDE WHEN UNSURE (unsure = within ±{band:.2f} of its threshold; drain3 = disagrees with exact)\n")
        print(head)
        for m in ["drain3"] + METHODS:
            fp = fn = 0
            calls = set()
            for it in lines:
                v, c = decide(it, m, band, answer)
                if c:
                    calls.add(c)
                fp += v == "NEW" and it["want"] == "KNOWN"
                fn += v == "KNOWN" and it["want"] == "NEW"
            print(f"{m:12}{len(calls):>7}{fp:>14}{fn:>12}{(n - fp - fn) / n:>10.4f}")

    J.cache = {k: v for k, v in J.cache.items() if k.startswith("gate|")}
    J.cost_and_time()


if __name__ == "__main__":
    main()
