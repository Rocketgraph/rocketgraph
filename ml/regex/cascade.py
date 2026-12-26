"""Pipeline: a similarity score filters first, Claude only judges the middle.

  score <  low   -> DIFFERENT (nothing close: new, no Claude call)
  score >= high  -> SAME      (near-identical: no Claude call)
  otherwise      -> ask Claude

Uses only cached Claude answers from llm_judge.py; makes no API calls.
    .venv/bin/python cascade.py [model]
"""
import contextlib
import io
import sys

sys.argv = sys.argv[:1] + sys.argv[1:2]
import llm_judge as J  # noqa: E402

with contextlib.redirect_stdout(io.StringIO()):
    pairs = J.loghub_pairs()
    J.method_verdicts(pairs)
for p in pairs:
    key = f"pair|{p['system']}|{p['a']}|{p['b']}"
    assert key in J.cache, "missing cached answer; run llm_judge.py first"
    p["claude"] = J.cache[key]["answer"]

N = len(pairs)
SAME_N = sum(p["want"] == "SAME" for p in pairs)
DIFF_N = N - SAME_N


def run(gate, low, high):
    calls = fa = miss = 0
    for p in pairs:
        s = p["score"][gate] if gate else None
        if gate and s < low:
            v = "DIFFERENT"
        elif gate and s >= high:
            v = "SAME"
        else:
            calls += 1
            v = p["claude"]
        if v == "DIFFERENT" and p["want"] == "SAME":
            fa += 1
        if v == "SAME" and p["want"] == "DIFFERENT":
            miss += 1
    right = N - fa - miss
    return calls, fa, miss, right


def row(label, gate, low, high):
    calls, fa, miss, right = run(gate, low, high)
    print(f"{label:34}{calls:>7} ({calls / N:>4.0%}){fa:>9}{miss:>8}{right / N:>8.2f}")


print(f"{N} pairs: {DIFF_N} truly different, {SAME_N} truly same\n")
print(f"{'setup':34}{'claude calls':>14}{'false':>9}{'missed':>8}{'acc':>8}")
print(f"{'':34}{'':>14}{'alarms':>9}")
row("Claude on everything", None, 0, 0)
for m in J.METHODS:
    row(f"{m} alone (threshold {J.THRESHOLDS[m]})", m, J.THRESHOLDS[m], J.THRESHOLDS[m])
print()
for m in J.METHODS:
    # Lowest cut that keeps false alarms at Claude's level, and never skip the top.
    best = None
    for k in range(0, 100):
        low = k / 100
        calls, fa, miss, right = run(m, low, 1.01)
        if fa <= run(None, 0, 0)[1] + 5:
            best = (low, calls)
    if best:
        row(f"{m} < {best[0]:.2f} -> new, else Claude", m, best[0], 1.01)
print()
for m in ("encoder", "fuzzy_edit", "word_ngram"):
    for low, high in ((0.5, 1.01), (0.7, 1.01), (0.8, 1.01), (0.7, 0.99), (0.8, 0.98)):
        row(f"{m}: <{low} new, >={high if high <= 1 else '-'} same", m, low, high)
