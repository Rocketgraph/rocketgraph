"""Streaming known/new check with memory in Postgres.

Same loghub 80/20 data as split_eval.py, but the incoming 20% is replayed in
time order and every decision is written back to Postgres:

  ml_regex_templates(org_id, system, template, verdict, decided_by, embedding)

so a template Claude has already judged is an exact match next time, and
near-copies find it as a neighbour. Neighbour search runs in Postgres:
  char_3gram  pg_trgm  (ORDER BY template <-> $1)
  encoder     pgvector (ORDER BY embedding <=> $1)
The 20 neighbours Postgres returns are then scored with the same matchers as
before, so the gate (threshold ± band) is identical to split_gate.py.

Truth for a streamed line: KNOWN if its labelled event appeared in the 80%
database or earlier in the stream, else NEW (the first sighting of an event).

Configs compared, each with and without memory:
  claude             Claude on every template with no exact match
  char_3gram ±0.10   Claude only when unsure
  encoder ±0.20      Claude only when unsure
"No memory" = the database never grows (what split_gate.py measured), scored
against the streaming truth; its Claude answers come from the cache.

    DATABASE_URL=... ANTHROPIC_API_KEY=... .venv/bin/python stream_pg.py [model]
"""
import csv
import hashlib
import os
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import psycopg

import llm_judge as J
from matchers import THRESHOLDS, embed, scores, _vectors
from split_eval import PROMPT
from sre_mask import mask

ROOT = J.ROOT
SPLIT = 0.8
K = 20
ORG = "eval-loghub"
CONFIGS = [("claude", None, None), ("char_3gram", "char_3gram", 0.10), ("encoder", "encoder", 0.20)]
TIMINGS = defaultdict(list)

SCHEMA = """
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE TABLE IF NOT EXISTS ml_regex_templates (
    id          bigserial PRIMARY KEY,
    org_id      text NOT NULL,
    system      text NOT NULL,
    template    text NOT NULL,
    verdict     text NOT NULL,          -- seed | known | new
    decided_by  text NOT NULL,          -- seed | algorithm | claude
    embedding   vector(384),
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, system, template)
);
CREATE INDEX IF NOT EXISTS ml_regex_templates_trgm ON ml_regex_templates USING gin (template gin_trgm_ops);
"""


def vec(t):
    embed([t])
    return "[" + ",".join(f"{x:.6f}" for x in _vectors[t]) + "]"


def load(name):
    with open(os.path.join(ROOT, name, f"{name}_2k.log_structured.csv"), newline="", errors="replace") as f:
        rows = list(csv.DictReader(f))
    cut = int(len(rows) * SPLIT)
    return rows[:cut], rows[cut:]


class Store:
    def __init__(self, org, system):
        self.db = psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)
        self.org, self.system = org, system

    def timed(self, label, sql, args):
        began = time.perf_counter()
        rows = self.db.execute(sql, args).fetchall()
        TIMINGS[label].append(time.perf_counter() - began)
        return rows

    def exact(self, t):
        return self.timed("exact", "SELECT verdict FROM ml_regex_templates WHERE org_id=%s AND system=%s AND template=%s",
                          (self.org, self.system, t))

    def neighbours(self, method, t):
        if method == "encoder":
            rows = self.timed("pgvector top20",
                              "SELECT template FROM ml_regex_templates WHERE org_id=%s AND system=%s "
                              "ORDER BY embedding <=> %s::vector LIMIT %s", (self.org, self.system, vec(t), K))
        else:
            rows = self.timed("pg_trgm top20",
                              "SELECT template FROM ml_regex_templates WHERE org_id=%s AND system=%s "
                              "ORDER BY template <-> %s LIMIT %s", (self.org, self.system, t, K))
        return [r[0] for r in rows]

    def add(self, t, verdict, decided_by):
        self.db.execute("INSERT INTO ml_regex_templates (org_id, system, template, verdict, decided_by, embedding) "
                        "VALUES (%s,%s,%s,%s,%s,%s::vector) ON CONFLICT DO NOTHING",
                        (self.org, self.system, t, verdict, decided_by, vec(t)))


def ask_claude(system, known, t):
    listing = "\n".join(f"  - {k}" for k in known)
    digest = hashlib.sha256(listing.encode()).hexdigest()[:12]
    return J.ask(f"stream|{system}|{t}|{digest}", PROMPT.format(system=system, known=listing, line=t),
                 ("KNOWN", "NEW"))["answer"]


def run_system(config, name):
    """Replay one system's incoming lines with memory. Returns per-line results."""
    label, method, band = config
    train, test = load(name)
    st = Store(f"{ORG}-{label}", name)
    st.db.execute("DELETE FROM ml_regex_templates WHERE org_id=%s AND system=%s", (st.org, name))
    for t in sorted({mask(r["Content"]) for r in train}):
        st.add(t, "seed", "seed")
    seen_events = {r["EventId"] for r in train}
    out, calls = [], 0
    for r in test:
        t = mask(r["Content"])
        want = "KNOWN" if r["EventId"] in seen_events else "NEW"
        seen_events.add(r["EventId"])
        if st.exact(t):
            out.append((want, "KNOWN"))
            continue
        near = st.neighbours(method or "encoder", t)
        if method is None:
            v, by = ask_claude(name, near, t), "claude"
            calls += 1
        else:
            s = max(scores(method, t, near)) if near else 0.0
            if s >= THRESHOLDS[method] + band:
                v, by = "KNOWN", "algorithm"
            elif s < THRESHOLDS[method] - band:
                v, by = "NEW", "algorithm"
            else:
                v, by = ask_claude(name, near, t), "claude"
                calls += 1
        st.add(t, (v or "NEW").lower(), by)
        out.append((want, v))
    st.db.close()
    return label, name, out, calls


def no_memory(config, names):
    """split_gate.py's fixed-database decisions, scored against streaming truth."""
    label, method, band = config
    out, calls = [], set()
    for name in names:
        train, test = load(name)
        db = sorted({mask(r["Content"]) for r in train})
        seen_events = {r["EventId"] for r in train}
        dbset = set(db)
        embed(db)
        vecs = np.stack([_vectors[t] for t in db])
        for r in test:
            t = mask(r["Content"])
            want = "KNOWN" if r["EventId"] in seen_events else "NEW"
            seen_events.add(r["EventId"])
            if t in dbset:
                out.append((want, "KNOWN"))
                continue
            if method is None:
                key = f"split|{name}|{t}"
                calls.add(key)
                out.append((want, J.cache.get(key, {}).get("answer")))
                continue
            embed([t])
            s = (vecs @ _vectors[t]).max() if method == "encoder" else max(scores(method, t, db))
            if s >= THRESHOLDS[method] + band:
                out.append((want, "KNOWN"))
            elif s < THRESHOLDS[method] - band:
                out.append((want, "NEW"))
            else:
                key = f"gate|{method}|{name}|{t}"
                calls.add(key)
                out.append((want, J.cache.get(key, {}).get("answer")))
    return out, len(calls)


def summary(out):
    fp = sum(w == "KNOWN" and v == "NEW" for w, v in out)
    fn = sum(w == "NEW" and v == "KNOWN" for w, v in out)
    return fp, fn, (len(out) - fp - fn) / len(out)


def main():
    db = psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)
    db.execute(SCHEMA)
    db.close()
    names = sorted(d for d in os.listdir(ROOT) if os.path.isfile(os.path.join(ROOT, d, f"{d}_2k.log_structured.csv")))
    # Load the encoder once, before the threads share it.
    for name in names:
        train, test = load(name)
        embed(sorted({mask(r["Content"]) for r in train + test}))
    with ThreadPoolExecutor(16) as pool:
        results = list(pool.map(lambda job: run_system(*job), [(c, n) for c in CONFIGS for n in names]))
    by_config = defaultdict(lambda: ([], 0))
    for label, name, out, calls in results:
        lines, c = by_config[label]
        by_config[label] = (lines + out, c + calls)

    n_new = sum(w == "NEW" for w, _ in next(iter(by_config.values()))[0])
    print(f"streamed {len(next(iter(by_config.values()))[0])} incoming lines; {n_new} are the first sighting of an event\n")
    print(f"{'setup':28}{'memory':>8}{'calls':>7}{'false alarms':>14}{'missed new':>12}{'accuracy':>10}")
    for config in CONFIGS:
        label, method, band = config
        name = "pure Claude" if method is None else f"{method} ±{band:.2f} -> Claude"
        out, calls = no_memory(config, names)
        fp, fn, acc = summary(out)
        print(f"{name:28}{'no':>8}{calls:>7}{fp:>14}{fn:>12}{acc:>10.4f}")
        out, calls = by_config[label]
        fp, fn, acc = summary(out)
        print(f"{'':28}{'yes':>8}{calls:>7}{fp:>14}{fn:>12}{acc:>10.4f}")

    print("\nPOSTGRES QUERY TIME (per query)\n")
    for label, ts in TIMINGS.items():
        ts = sorted(ts)
        print(f"  {label:16} n={len(ts):>6}  median {ts[len(ts) // 2] * 1000:6.2f} ms  p90 {ts[int(len(ts) * 0.9)] * 1000:6.2f} ms")
    J.cache = {k: v for k, v in J.cache.items() if k.startswith("stream|")}
    J.cost_and_time()


if __name__ == "__main__":
    main()
