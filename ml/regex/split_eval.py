"""80/20 split: does each incoming log line's event already exist?

For each loghub system (2k lines, in time order): the first 80% of lines are
the database of known events, the last 20% are incoming. Truth: an incoming
line is KNOWN if its labelled EventId appears in the first 80%, else NEW.
Positive = NEW (what would raise an alert):
  FP = said new, event was already known (false alarm)
  FN = said known, event was new (missed)

Every method first masks with sre_mask; an exact template match is KNOWN.
Otherwise:
  drain3            trained on the 80%, then match() each incoming line
  similarity        nearest known template of that system >= threshold
  claude            asked once per unique unmatched template, shown the 20
                    closest known templates (15 by encoder, 5 by word n-gram)
  encoder->claude   encoder < 0.80 is NEW without asking, else Claude

    ANTHROPIC_API_KEY=... .venv/bin/python split_eval.py [model]
"""
import csv
import os
import sys
from collections import defaultdict

import numpy as np
from drain3 import TemplateMiner
from drain3.template_miner_config import TemplateMinerConfig

import llm_judge as J
from matchers import THRESHOLDS, embed, scores, _vectors
from sre_mask import mask

ROOT = J.ROOT
SPLIT = 0.8
METHODS = J.METHODS
K_ENC, K_NGRAM = 15, 5
GATE = 0.80
LAST = []

PROMPT = """You are an SRE checking whether an incoming log line is a known event.
System: {system}. Variable values were masked (<NUM>, <ID>, <IP>, <HEX>, ...),
but masking is imperfect, so some ids, names and numbers may still be visible.

Known event templates (the closest ones from the database):
{known}

Incoming line: {line}

Is the incoming line the same event type as one of the known templates (the
same log statement, differing only in variable values), or a NEW event type
that is not in the list? Answer with exactly one word on the last line:
KNOWN or NEW."""


def drain_split(train, test):
    cfg = TemplateMinerConfig()
    cfg.drain_sim_th = 0.5
    cfg.drain_depth = 4
    cfg.parametrize_numeric_tokens = False
    miner = TemplateMiner(config=cfg)
    for r in train:
        miner.add_log_message(r["Content"])
    return ["KNOWN" if miner.match(r["Content"]) else "NEW" for r in test]


def main():
    names = sorted(d for d in os.listdir(ROOT) if os.path.isfile(os.path.join(ROOT, d, f"{d}_2k.log_structured.csv")))
    lines = []                 # one dict per incoming line
    jobs, job_index = [], {}   # Claude questions, one per unique unmatched template
    retrieval_hit = retrieval_n = 0
    for name in names:
        with open(os.path.join(ROOT, name, f"{name}_2k.log_structured.csv"), newline="", errors="replace") as f:
            rows = list(csv.DictReader(f))
        cut = int(len(rows) * SPLIT)
        train, test = rows[:cut], rows[cut:]
        known_events = {r["EventId"] for r in train}
        db = defaultdict(set)                       # masked template -> events (for retrieval check)
        for r in train:
            db[mask(r["Content"])].add(r["EventId"])
        pool = sorted(db)
        embed(pool)
        pool_vecs = np.stack([_vectors[t] for t in pool])
        drain = drain_split(train, test)

        cache_sim = {}
        for r, dv in zip(test, drain):
            t = mask(r["Content"])
            it = {"system": name, "t": t, "want": "KNOWN" if r["EventId"] in known_events else "NEW",
                  "v": {"drain3": dv}, "s": {}}
            if t in db:
                for m in ["exact"] + METHODS + ["claude", "encoder->claude"]:
                    it["v"][m] = "KNOWN"
                it["v"]["drain3"] = dv
                lines.append(it)
                continue
            it["v"]["exact"] = "NEW"
            if t not in cache_sim:
                embed([t])
                s = {m: max(scores(m, t, pool)) for m in METHODS if m != "encoder"}
                enc = pool_vecs @ _vectors[t]
                s["encoder"] = float(enc.max())
                top = [pool[i] for i in np.argsort(-enc)[:K_ENC]]
                ng = scores("word_ngram", t, pool)
                for i in np.argsort(-np.array(ng))[:K_NGRAM]:
                    if pool[i] not in top:
                        top.append(pool[i])
                cache_sim[t] = (s, top)
                key = f"split|{name}|{t}"
                if key not in job_index:
                    job_index[key] = len(jobs)
                    listing = "\n".join(f"  - {k}" for k in top)
                    jobs.append((key, PROMPT.format(system=name, known=listing, line=t), ("KNOWN", "NEW")))
                # Did retrieval put the right event in front of Claude?
                if r["EventId"] in known_events:
                    retrieval_n += 1
                    retrieval_hit += any(r["EventId"] in db[k] for k in top)
            s, _ = cache_sim[t]
            it["s"] = s
            it["key"] = f"split|{name}|{t}"
            for m in METHODS:
                it["v"][m] = "KNOWN" if s[m] >= THRESHOLDS[m] else "NEW"
            lines.append(it)

    print(f"{len(lines)} incoming lines: {sum(i['want'] == 'NEW' for i in lines)} are a NEW event, "
          f"{sum(i['want'] == 'KNOWN' for i in lines)} a known one")
    print(f"exact template matches: {sum(i['v']['exact'] == 'KNOWN' for i in lines)} lines; "
          f"unique unmatched templates sent to Claude: {len(jobs)}")
    print(f"retrieval: the right known event was among Claude's candidates for "
          f"{retrieval_hit}/{retrieval_n} unmatched templates of known events\n", flush=True)

    answers = {j[0]: r for j, r in zip(jobs, J.ask_all(jobs))}
    gated_calls = 0
    for it in lines:
        if "key" not in it:
            continue
        a = answers[it["key"]]["answer"]
        it["v"]["claude"] = a
        it["v"]["encoder->claude"] = "NEW" if it["s"]["encoder"] < GATE else a
    gated_calls = len({it["key"] for it in lines if "key" in it and it["s"]["encoder"] >= GATE})

    cols = [(m, (lambda m: lambda it: it["v"][m])(m))
            for m in ["exact", "drain3"] + METHODS + ["claude", "encoder->claude"]]
    global LAST
    LAST = lines
    J.table(f"PER INCOMING LINE, positive = NEW (n={len(lines)})", lines, cols, "NEW")

    # Per unique (system, template): what an operator would see as alerts.
    uniq = {}
    for it in lines:
        uniq.setdefault((it["system"], it["t"], it["want"]), it)
    J.table(f"PER UNIQUE TEMPLATE, positive = NEW (n={len(uniq)})", list(uniq.values()), cols, "NEW")

    print(f"\nClaude calls: {len(jobs)} without the gate, {gated_calls} with encoder < {GATE} -> new")
    print(f"  (out of {len(lines)} incoming lines)")
    per_sys = defaultdict(lambda: [0, 0, 0])
    for it in lines:
        c = per_sys[it["system"]]
        c[0] += 1
        c[1] += it["want"] == "NEW"
    for key in answers:
        per_sys[key.split("|")[1]][2] += 1
    print(f"\n{'system':12}{'incoming':>9}{'new lines':>10}{'calls':>7}")
    for s, (n, new, calls) in sorted(per_sys.items()):
        print(f"{s:12}{n:>9}{new:>10}{calls:>7}")
    J.cache = {k: v for k, v in J.cache.items() if k.startswith("split|")}
    J.cost_and_time()


if __name__ == "__main__":
    main()
