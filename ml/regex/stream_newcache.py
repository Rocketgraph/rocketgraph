"""Seen-before vs a daily "new" cache, no groups.

Two kinds of row in ml_regex_templates (verdict column):
  seed / known   seen before: the history, plus templates Claude recognised
  new            today's new cache: templates judged new (wiped daily)

Per incoming line (last 20% of each loghub system, in time order):
  exact template in a store                -> that store's label, no call
  [char_3gram] nearest row >= 0.95         -> that row's label, no call
  [char_3gram] nearest row <  0.75         -> NEW (added to the new cache)
  otherwise                                -> Claude, shown the 20 nearest
                                              seen-before templates;
                                              NEW -> new cache, KNOWN -> seen
"pure claude" skips the algorithm: any non-exact line goes to Claude.

Truth (the new cache lasts the whole day): a line is NEW if its labelled
event is not in the history (first 80%). Same truth as split_eval.py.

    DATABASE_URL=... ANTHROPIC_API_KEY=... .venv/bin/python stream_newcache.py [model]
"""
import os
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

import psycopg

import llm_judge as J
from matchers import THRESHOLDS, embed, scores
from sre_mask import mask
from stream_pg import SCHEMA, Store, ask_claude, load, TIMINGS

ORG = "eval-newcache"
BAND = 0.10
K = 20


def known_neighbours(st, method, t):
    """The K nearest seen-before templates (Claude only judges against history)."""
    if method == "encoder":
        sql = ("SELECT template FROM ml_regex_templates WHERE org_id=%s AND system=%s AND verdict <> 'new' "
               "ORDER BY embedding <=> %s::vector LIMIT %s")
        from stream_pg import vec
        arg = vec(t)
    else:
        sql = ("SELECT template FROM ml_regex_templates WHERE org_id=%s AND system=%s AND verdict <> 'new' "
               "ORDER BY template <-> %s LIMIT %s")
        arg = t
    return [r[0] for r in st.timed(f"{method} top20", sql, (st.org, st.system, arg, K))]


def run_system(label, method, name):
    train, test = load(name)
    st = Store(f"{ORG}-{label}", name)
    st.db.execute("DELETE FROM ml_regex_templates WHERE org_id=%s AND system=%s", (st.org, name))
    for t in sorted({mask(r["Content"]) for r in train}):
        st.add(t, "seed", "seed")
    history = {r["EventId"] for r in train}
    out, calls, by = [], 0, defaultdict(int)
    for r in test:
        t = mask(r["Content"])
        want = "KNOWN" if r["EventId"] in history else "NEW"
        hit = st.timed("exact", "SELECT verdict FROM ml_regex_templates WHERE org_id=%s AND system=%s AND template=%s",
                       (st.org, name, t))
        if hit:
            v = "NEW" if hit[0][0] == "new" else "KNOWN"
            by["exact " + v.lower()] += 1
            out.append((want, v))
            continue
        v = None
        who = "algorithm"
        if method == "char_3gram":
            near = st.timed("pg_trgm all", "SELECT template, verdict FROM ml_regex_templates WHERE org_id=%s AND "
                            "system=%s ORDER BY template <-> %s LIMIT %s", (st.org, name, t, K))
            if near:
                s = scores("char_3gram", t, [n[0] for n in near])
                i = max(range(len(s)), key=lambda j: s[j])
                if s[i] >= THRESHOLDS["char_3gram"] + BAND:
                    v = "NEW" if near[i][1] == "new" else "KNOWN"
                    by["algorithm close to " + ("new cache" if v == "NEW" else "seen")] += 1
                elif s[i] < THRESHOLDS["char_3gram"] - BAND:
                    v = "NEW"
                    by["algorithm nothing close"] += 1
            else:
                v = "NEW"
        if v is None:
            calls += 1
            who = "claude"
            v = ask_claude(name, known_neighbours(st, "encoder" if method is None else method, t), t) or "NEW"
            by["claude " + v.lower()] += 1
        st.add(t, "new" if v == "NEW" else "known", who)
        out.append((want, v))
    st.db.close()
    return label, out, calls, by


def main():
    db = psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)
    db.execute(SCHEMA)
    db.close()
    names = sorted(d for d in os.listdir(J.ROOT) if os.path.isfile(os.path.join(J.ROOT, d, f"{d}_2k.log_structured.csv")))
    for name in names:
        train, test = load(name)
        embed(sorted({mask(r["Content"]) for r in train + test}))
    configs = [("claude", None), ("char_3gram", "char_3gram")]
    with ThreadPoolExecutor(16) as pool:
        results = list(pool.map(lambda job: run_system(*job), [(l, m, n) for l, m in configs for n in names]))

    total = defaultdict(lambda: [[], 0, defaultdict(int)])
    for label, out, calls, by in results:
        t = total[label]
        t[0] += out
        t[1] += calls
        for k, v in by.items():
            t[2][k] += v
    n = len(total["claude"][0])
    print(f"{n} incoming lines, {sum(w == 'NEW' for w, _ in total['claude'][0])} truly new (event not in history)\n")
    print(f"{'setup':40}{'calls':>7}{'false alarms':>14}{'missed new':>12}{'accuracy':>10}")
    print(f"{'pure Claude, no cache (split_eval)':40}{668:>7}{43:>14}{8:>12}{(n - 51) / n:>10.4f}")
    print(f"{'char3 ±0.10 -> Claude, no cache (split_gate)':40}{400:>7}{25:>14}{7:>12}{(n - 32) / n:>10.4f}")
    for label, name in (("claude", "pure Claude + new cache"), ("char_3gram", "char3 ±0.10 -> Claude + new cache")):
        out, calls, by = total[label]
        fp = sum(w == "KNOWN" and v == "NEW" for w, v in out)
        fn = sum(w == "NEW" and v == "KNOWN" for w, v in out)
        print(f"{name:40}{calls:>7}{fp:>14}{fn:>12}{(n - fp - fn) / n:>10.4f}")
    for label in ("claude", "char_3gram"):
        print(f"\nhow {label} lines were decided:")
        for k, v in sorted(total[label][2].items(), key=lambda kv: -kv[1]):
            print(f"  {k:32}{v:>6}")
    print("\nPOSTGRES QUERY TIME (per query)\n")
    for label, ts in TIMINGS.items():
        ts = sorted(ts)
        print(f"  {label:16} n={len(ts):>6}  median {ts[len(ts) // 2] * 1000:6.2f} ms  p90 {ts[int(len(ts) * 0.9)] * 1000:6.2f} ms")


if __name__ == "__main__":
    main()
