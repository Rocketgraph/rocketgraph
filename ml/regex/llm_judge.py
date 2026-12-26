"""Claude as a judge next to every algorithm, scored against labels.

Part 1, loghub pairs (labels from LogPAI):
  DIFFERENT pairs: two labelled events whose templates differ by a small
    word edit (loghub_edges.classify), plus any pair of events that some
    similarity method merges at its usual threshold. These are the hard ones.
  SAME pairs: two lines of the SAME labelled event that the regex masker
    turned into different templates (up to 3 per event).
  Each pair is shown as two masked raw lines (sre_mask), so every method
  sees the same text.

Part 2, our 36-probe bench: for each probe that is not already a known
template, Claude sees the known templates of that service and level and
says whether the probe is one of them (variant) or a new event.

"Positive" means DIFFERENT / new, the thing that would raise an alert:
  FP = called different, actually the same event (false alarm)
  FN = called the same, actually different (missed)

    ANTHROPIC_API_KEY=... .venv/bin/python llm_judge.py [model]

Answers are cached in llm_cache_<model>.jsonl, so a rerun costs nothing.
"""
import csv
import json
import os
import random
import re
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations

import anthropic

import bench
from loghub_edges import classify, drain_groups
from matchers import THRESHOLDS, embed, scores
from sre_mask import mask

MODEL = sys.argv[1] if len(sys.argv) > 1 else "claude-haiku-5-5"
ROOT = os.environ.get("LOGHUB_DIR", "loghub")
HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, f"llm_cache_{MODEL}.jsonl")
METHODS = ["tfidf", "word_ngram", "char_3gram", "fuzzy_edit", "fuzzy_set", "encoder"]
SAME_PER_EVENT = 3
random.seed(7)

PAIR_PROMPT = """You are an SRE grouping log lines into event types.
Two log lines come from the same system ({system}). Variable values were masked
(<NUM>, <ID>, <IP>, <HEX>, <TS>, ...), but masking is imperfect, so some ids,
names and numbers may still be visible.

Line A: {a}
Line B: {b}

Were both lines produced by the same event type (the same log statement,
differing only in variable values such as ids, names, counts or sizes), or by
different event types (a different action, state, outcome or fixed message)?
Answer with exactly one word on the last line: SAME or DIFFERENT."""

PROBE_PROMPT = """You are an SRE watching logs for service "{service}" at level {level}.
These message templates are already known as normal (variables masked):
{known}

A new line arrived (masked): {line}

Is the new line the same event as one of the known templates (it may be
reworded, have an extra field, or contain a typo), or a NEW event that means
something different happened? Answer with exactly one word on the last line:
KNOWN or NEW."""


# ---------- Claude ----------

client = anthropic.Anthropic(max_retries=6)
cache = {}
if os.path.exists(CACHE):
    for row in open(CACHE):
        r = json.loads(row)
        cache[r["key"]] = r


def ask(key, prompt, words):
    if key in cache:
        return cache[key]
    began = time.perf_counter()
    try:
        msg = client.messages.create(
            model=MODEL,
            max_tokens=2048,
            output_config={"effort": "medium"},
            messages=[{"role": "user", "content": prompt}],
        )
    except anthropic.BadRequestError as e:
        return {"key": key, "answer": None, "error": e.message}
    took = time.perf_counter() - began
    answer = None
    if msg.stop_reason != "refusal":
        text = "".join(b.text for b in msg.content if b.type == "text").strip().upper()
        last = text.splitlines()[-1] if text else ""
        for w in words:
            if w in last:
                answer = w
    r = {"key": key, "answer": answer, "ms": round(took * 1000),
         "in": msg.usage.input_tokens, "out": msg.usage.output_tokens, "stop": msg.stop_reason}
    with open(CACHE, "a") as f:
        f.write(json.dumps(r) + "\n")
    cache[key] = r
    return r


def ask_all(jobs):
    with ThreadPoolExecutor(8) as pool:
        return list(pool.map(lambda j: ask(*j), jobs))


# ---------- Part 1: loghub pairs ----------

def loghub_pairs():
    names = sorted(d for d in os.listdir(ROOT) if os.path.isfile(os.path.join(ROOT, d, f"{d}_2k.log_structured.csv")))
    pairs = []
    for name in names:
        with open(os.path.join(ROOT, name, f"{name}_2k.log_structured.csv"), newline="", errors="replace") as f:
            rows = list(csv.DictReader(f))
        cluster = drain_groups(rows)
        tmpl, first, forms = {}, {}, defaultdict(dict)
        for r, c in zip(rows, cluster):
            e = r["EventId"]
            tmpl[e] = r["EventTemplate"]
            m = mask(r["Content"])
            first.setdefault(e, (m, c))
            forms[e].setdefault(m, c)
        ids = sorted(tmpl)

        # Pairs any similarity method merges, on the labelled templates.
        texts = [tmpl[i] for i in ids]
        embed(texts)
        merged = set()
        for m in METHODS:
            for i, a in enumerate(ids):
                s = scores(m, tmpl[a], texts)
                merged |= {(a, ids[j]) for j in range(i + 1, len(ids)) if s[j] >= THRESHOLDS[m]}

        for a, b in combinations(ids, 2):
            kind = classify(tmpl[a], tmpl[b])
            if kind is None and (a, b) in merged:
                kind = "merged"
            if kind is None or first[a][0] == first[b][0]:
                continue
            pairs.append({"system": name, "a": first[a][0], "b": first[b][0], "want": "DIFFERENT",
                          "kind": kind, "drain_same": first[a][1] == first[b][1]})

        for e in ids:
            fs = sorted(forms[e])
            if len(fs) < 2:
                continue
            cand = list(combinations(fs, 2))
            for x, y in random.sample(cand, min(SAME_PER_EVENT, len(cand))):
                pairs.append({"system": name, "a": x, "b": y, "want": "SAME", "kind": "same event",
                              "drain_same": forms[e][x] == forms[e][y]})
    return pairs


def method_verdicts(pairs):
    """Each algorithm's SAME/DIFFERENT for every pair, at its usual threshold,
    plus the raw scores so the best threshold can be found."""
    by_system = defaultdict(list)
    for p in pairs:
        by_system[p["system"]].append(p)
    embed([p["a"] for p in pairs] + [p["b"] for p in pairs])
    for system, ps in by_system.items():
        pool = sorted({p["a"] for p in ps} | {p["b"] for p in ps})   # TF-IDF weights per system
        index = {t: i for i, t in enumerate(pool)}
        for p in ps:
            p["score"] = {}
            for m in METHODS:
                if m == "tfidf":
                    p["score"][m] = scores(m, p["a"], pool)[index[p["b"]]]
                else:
                    p["score"][m] = scores(m, p["a"], [p["b"]])[0]
            p["verdict"] = {m: "SAME" if p["score"][m] >= THRESHOLDS[m] else "DIFFERENT" for m in METHODS}
            p["verdict"]["exact"] = "DIFFERENT"          # masked forms always differ here
            p["verdict"]["drain3"] = "SAME" if p["drain_same"] else "DIFFERENT"


def confusion(items, get, positive):
    tp = fp = tn = fn = none = 0
    for it in items:
        got = get(it)
        if got is None:
            none += 1
            continue
        if got == positive:
            if it["want"] == positive:
                tp += 1
            else:
                fp += 1
        elif it["want"] == positive:
            fn += 1
        else:
            tn += 1
    n = tp + fp + tn + fn
    return {"tp": tp, "fp": fp, "tn": tn, "fn": fn, "none": none,
            "acc": (tp + tn) / n if n else 0,
            "prec": tp / (tp + fp) if tp + fp else 0,
            "rec": tp / (tp + fn) if tp + fn else 0,
            "bal": ((tp / (tp + fn) if tp + fn else 0) + (tn / (tn + fp) if tn + fp else 0)) / 2}


def table(title, items, columns, positive):
    print(f"\n{title}\n")
    print(f"{'method':22}{'TP':>6}{'FP':>6}{'TN':>6}{'FN':>6}{'acc':>7}{'bal acc':>9}{'precision':>11}{'recall':>8}")
    for name, get in columns:
        c = confusion(items, get, positive)
        extra = f"   ({c['none']} unanswered)" if c["none"] else ""
        print(f"{name:22}{c['tp']:>6}{c['fp']:>6}{c['tn']:>6}{c['fn']:>6}{c['acc']:>7.2f}{c['bal']:>9.2f}"
              f"{c['prec']:>11.2f}{c['rec']:>8.2f}{extra}")


def best_threshold(pairs, m):
    best = (0, 0)
    for k in range(101):
        t = k / 100
        right = sum((p["score"][m] >= t) == (p["want"] == "SAME") for p in pairs)
        best = max(best, (right, t))
    return best


def part1():
    pairs = loghub_pairs()
    method_verdicts(pairs)
    jobs = [(f"pair|{p['system']}|{p['a']}|{p['b']}",
             PAIR_PROMPT.format(system=p["system"], a=p["a"], b=p["b"]), ("SAME", "DIFFERENT")) for p in pairs]
    print(f"Part 1: {len(pairs)} loghub pairs "
          f"({sum(p['want'] == 'DIFFERENT' for p in pairs)} different, {sum(p['want'] == 'SAME' for p in pairs)} same); "
          f"asking {MODEL} ...", flush=True)
    for p, r in zip(pairs, ask_all(jobs)):
        p["verdict"]["claude"] = r["answer"]
        p["llm"] = r

    cols = [(m, (lambda m: lambda p: p["verdict"][m])(m)) for m in ["exact", "drain3"] + METHODS + ["claude"]]
    table(f"LOGHUB PAIRS, positive = DIFFERENT event (n={len(pairs)})", pairs, cols, "DIFFERENT")

    print("\nBEST THRESHOLD per similarity method (tuned on this set, optimistic)\n")
    for m in METHODS:
        right, t = best_threshold(pairs, m)
        print(f"  {m:12} {right}/{len(pairs)} = {right / len(pairs):.2f} at {t:.2f}")

    print("\nRIGHT PER KIND OF PAIR\n")
    kinds = ["swap1", "swap2", "insert", "negation", "merged", "same event"]
    ms = ["drain3"] + METHODS + ["claude"]
    print(f"{'kind':12}{'n':>5}" + "".join(f"{m:>12}" for m in ms))
    for k in kinds:
        sel = [p for p in pairs if p["kind"] == k]
        if sel:
            print(f"{k:12}{len(sel):>5}" + "".join(f"{sum(p['verdict'][m] == p['want'] for p in sel):>12}" for m in ms))

    # The one-word outcome flips from loghub_tag.py, if that file exists.
    try:
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            from loghub_tag import tag
        flips = []
        for p in pairs:
            if p["kind"] == "swap1":
                x, y = p["a"].split(), p["b"].split()
                d = [(u, v) for u, v in zip(x, y) if u != v] if len(x) == len(y) else []
                if len(d) == 1 and tag(*d[0]) == "flip":
                    flips.append(p)
        print(f"{'(flips)':12}{len(flips):>5}" + "".join(f"{sum(p['verdict'][m] == 'DIFFERENT' for p in flips):>12}" for m in ms))
    except Exception:
        pass

    wrong = [p for p in pairs if p["verdict"]["claude"] not in (None, p["want"])]
    print(f"\nCLAUDE WRONG ({len(wrong)}), first 25\n")
    for p in wrong[:25]:
        print(f"  [{p['system']} {p['kind']}] want {p['want']}\n      {p['a'][:110]}\n      {p['b'][:110]}")
    return pairs


# ---------- Part 2: our bench ----------

def part2():
    pool = bench.known_pool()
    items, jobs = [], []
    for service, level, line, want, kind in bench.PROBES:
        t = mask(line)
        known = sorted(pool.get((service, level), set()))
        if t in known:
            continue                                     # the masker alone makes it known
        if not known:
            continue                                     # new level: nothing to compare with
        items.append({"want": "NEW" if want == "new" else "KNOWN", "kind": kind, "line": line})
        listing = "\n".join(f"  - {k}" for k in known)
        jobs.append((f"probe|{service}|{level}|{t}",
                     PROBE_PROMPT.format(service=service, level=level, known=listing, line=t), ("KNOWN", "NEW")))
        items[-1]["verdict"] = {}
        for m in METHODS:
            v, _, _ = bench.judge(m, THRESHOLDS[m], (service, level, line), pool)
            items[-1]["verdict"][m] = "NEW" if v == "new" else "KNOWN"
    print(f"\nPart 2: {len(items)} bench probes that need a judgement; asking {MODEL} ...", flush=True)
    for it, r in zip(items, ask_all(jobs)):
        it["verdict"]["claude"] = r["answer"]
    cols = [(m, (lambda m: lambda it: it["verdict"][m])(m)) for m in METHODS + ["claude"]]
    table(f"BENCH PROBES, positive = NEW (n={len(items)})", items, cols, "NEW")
    for it in items:
        if it["verdict"]["claude"] != it["want"]:
            print(f"  claude wrong: want {it['want']:5} [{it['kind']}] {it['line'][:90]}")


def cost_and_time():
    rs = [r for r in cache.values() if r.get("answer") is not None or r.get("in")]
    if not rs:
        return
    tin = sum(r.get("in", 0) for r in rs)
    tout = sum(r.get("out", 0) for r in rs)
    ms = sorted(r["ms"] for r in rs if "ms" in r)
    price = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.0, 10.0), "claude-opus-5-5": (4.0, 20.0)}
    pin, pout = price.get(MODEL, (0, 0))
    dollars = tin / 1e6 * pin + tout / 1e6 * pout
    print(f"\nCLAUDE COST AND TIME ({MODEL}, {len(rs)} calls)\n")
    print(f"  tokens in {tin:,}  out {tout:,} (incl. thinking)   cost ${dollars:.3f}  = ${dollars / len(rs) * 1000:.2f} per 1,000 calls")
    if ms:
        print(f"  latency per call: median {ms[len(ms) // 2]} ms, p90 {ms[int(len(ms) * 0.9)]} ms")


if __name__ == "__main__":
    part1()
    part2()
    cost_and_time()
