"""Evolving event groups in Postgres: a line joins a group or starts one.

There is no separate "known database": everything is a group.
  ml_regex_groups   (id, org_id, system, origin seed|stream, lines, first_seen)
  ml_regex_members  (org_id, system, template, group_id, decided_by, embedding)

Seeding (first 80% of each loghub system, no Claude): every masked template
joins the group of its nearest member when it is clearly close (char 3-gram
>= 0.95 to that member and >= 0.85 to the group's founding member), else it
founds a new group.

Streaming (last 20%, in time order), per line:
  template already a member              -> join that group, no call
  best member >= 0.95 and founder >= 0.85 -> join, no call
  best member <  0.75                     -> new group (NEW), no call
  otherwise                               -> Claude picks one of the nearest
                                             groups or NONE (new group)
Founding a group during the stream is the "new" verdict; joining any group,
seeded or founded earlier in the stream, is "known".

Truth: a line is NEW if it is the first sighting of its labelled event
(not in the first 80%, not earlier in the stream).
Grouping accuracy (loghub GA): share of all 2,000 lines whose group holds
exactly the lines of their labelled event.

    DATABASE_URL=... ANTHROPIC_API_KEY=... .venv/bin/python groups_pg.py [model]
"""
import csv
import hashlib
import json
import os
import re
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

import psycopg

import llm_judge as J
from loghub_edges import drain_groups
from matchers import char_3gram
from sre_mask import mask

ROOT = J.ROOT
SPLIT = 0.8
ORG = "eval-groups"
JOIN = 0.95          # clear join, to the nearest member
CORE = 0.85          # and to the group's founding member, so groups cannot creep
NEW_BELOW = 0.75     # nothing this close: a new group
TOP_MEMBERS = 30     # members pulled from Postgres per line
SHOW_GROUPS = 8      # groups shown to Claude
SHOW_MEMBERS = 3     # members shown per group
TIMINGS = defaultdict(list)

SCHEMA = """
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE TABLE IF NOT EXISTS ml_regex_groups (
    id          bigserial PRIMARY KEY,
    org_id      text NOT NULL,
    system      text NOT NULL,
    origin      text NOT NULL,           -- seed | stream
    founder     text NOT NULL,           -- first member's template
    lines       integer NOT NULL DEFAULT 0,
    first_seen  timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS ml_regex_members (
    id          bigserial PRIMARY KEY,
    org_id      text NOT NULL,
    system      text NOT NULL,
    template    text NOT NULL,
    group_id    bigint NOT NULL REFERENCES ml_regex_groups(id) ON DELETE CASCADE,
    decided_by  text NOT NULL,           -- seed | algorithm | claude
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, system, template)
);
CREATE INDEX IF NOT EXISTS ml_regex_members_trgm ON ml_regex_members USING gin (template gin_trgm_ops);
"""

PROMPT = """You are an SRE grouping log lines into event types.
System: {system}. Variable values were masked (<NUM>, <ID>, <IP>, <HEX>, ...),
but masking is imperfect, so some ids, names and numbers may still be visible.

Existing event groups (each shows a few of its member templates):
{groups}

Incoming line: {line}

Does the incoming line belong to one of these groups (the same log statement,
differing only in variable values), or is it a different event type that
needs a NEW group? Answer on the last line with exactly "GROUP <number>" or
"NONE"."""


def load(name):
    with open(os.path.join(ROOT, name, f"{name}_2k.log_structured.csv"), newline="", errors="replace") as f:
        rows = list(csv.DictReader(f))
    cut = int(len(rows) * SPLIT)
    return rows[:cut], rows[cut:]


class Groups:
    """One system's groups, kept in Postgres."""

    def __init__(self, system):
        self.db = psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)
        self.system = system
        self.db.execute("DELETE FROM ml_regex_groups WHERE org_id=%s AND system=%s", (ORG, system))

    def q(self, label, sql, args):
        began = time.perf_counter()
        rows = self.db.execute(sql, args).fetchall()
        TIMINGS[label].append(time.perf_counter() - began)
        return rows

    def found(self, template, origin, decided_by):
        gid = self.db.execute("INSERT INTO ml_regex_groups (org_id, system, origin, founder) VALUES (%s,%s,%s,%s) "
                              "RETURNING id", (ORG, self.system, origin, template)).fetchone()[0]
        self.join(template, gid, decided_by)
        return gid

    def join(self, template, gid, decided_by):
        self.db.execute("INSERT INTO ml_regex_members (org_id, system, template, group_id, decided_by) "
                        "VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", (ORG, self.system, template, gid, decided_by))

    def count(self, gid):
        self.db.execute("UPDATE ml_regex_groups SET lines = lines + 1 WHERE id=%s", (gid,))

    def member(self, template):
        rows = self.q("exact member", "SELECT group_id FROM ml_regex_members WHERE org_id=%s AND system=%s AND template=%s",
                      (ORG, self.system, template))
        return rows[0][0] if rows else None

    def nearest(self, template):
        """Nearest members by pg_trgm, with each one's group and founder."""
        return self.q("pg_trgm nearest",
                      "SELECT m.template, m.group_id, g.founder, g.origin FROM ml_regex_members m "
                      "JOIN ml_regex_groups g ON g.id = m.group_id "
                      "WHERE m.org_id=%s AND m.system=%s ORDER BY m.template <-> %s LIMIT %s",
                      (ORG, self.system, template, TOP_MEMBERS))

    def members_of(self, gid):
        return [r[0] for r in self.db.execute(
            "SELECT template FROM ml_regex_members WHERE group_id=%s ORDER BY id LIMIT %s", (gid, SHOW_MEMBERS))]


def best_group(template, near):
    """(group, best member score, founder score) for the closest group."""
    best = {}
    for member, gid, founder, _ in near:
        s = char_3gram(template, member)
        if gid not in best or s > best[gid][0]:
            best[gid] = (s, char_3gram(template, founder))
    if not best:
        return None, 0.0, 0.0, []
    ranked = sorted(best.items(), key=lambda kv: -kv[1][0])
    gid, (s, core) = ranked[0]
    return gid, s, core, [g for g, _ in ranked]


def seed(groups, train):
    """Build starting groups from history, without Claude, in time order."""
    line_group = []
    for r in train:
        t = mask(r["Content"])
        gid = groups.member(t)
        if gid is None:
            gid, s, core, _ = best_group(t, groups.nearest(t))
            if gid is not None and s >= JOIN and core >= CORE:
                groups.join(t, gid, "seed")
            else:
                gid = groups.found(t, "seed", "seed")
        line_group.append(gid)
    return line_group


def run_system(name):
    train, test = load(name)
    groups = Groups(name)
    line_group = seed(groups, train)
    seen_events = {r["EventId"] for r in train}
    out, calls = [], 0
    for r in test:
        t = mask(r["Content"])
        want = "NEW" if r["EventId"] not in seen_events else "KNOWN"
        seen_events.add(r["EventId"])
        gid = groups.member(t)
        verdict = "KNOWN"
        if gid is None:
            near = groups.nearest(t)
            best, s, core, ranked = best_group(t, near)
            if best is not None and s >= JOIN and core >= CORE:
                gid = best
                groups.join(t, gid, "algorithm")
            elif best is None or s < NEW_BELOW:
                gid = groups.found(t, "stream", "algorithm")
                verdict = "NEW"
            else:
                calls += 1
                choice = choose(name, groups, ranked, t)
                if choice is None:
                    gid = groups.found(t, "stream", "claude")
                    verdict = "NEW"
                else:
                    gid = choice
                    groups.join(t, gid, "claude")
        groups.count(gid)
        line_group.append(gid)
        out.append((want, verdict))
    origin = dict(groups.db.execute("SELECT id, origin FROM ml_regex_groups WHERE org_id=%s AND system=%s",
                                    (ORG, name)).fetchall())
    groups.db.close()
    return name, out, calls, line_group, [r["EventId"] for r in train + test], origin


def choose(system, groups, ranked, t):
    """Claude picks a group number or NONE. Returns a group id or None."""
    shown = ranked[:SHOW_GROUPS]
    listing = "\n".join(f"  GROUP {i + 1}:\n" + "\n".join(f"    - {m}" for m in groups.members_of(g))
                        for i, g in enumerate(shown))
    prompt = PROMPT.format(system=system, groups=listing, line=t)
    key = f"groups|{system}|{t}|{hashlib.sha256(listing.encode()).hexdigest()[:12]}"
    if key not in J.cache:
        began = time.perf_counter()
        msg = J.client.messages.create(model=J.MODEL, max_tokens=2048, output_config={"effort": "medium"},
                                       messages=[{"role": "user", "content": prompt}])
        text = "".join(b.text for b in msg.content if b.type == "text").strip()
        last = text.splitlines()[-1].upper() if text else ""
        m = re.search(r"GROUP\s*(\d+)", last)
        answer = int(m.group(1)) if m else None
        J.cache[key] = {"key": key, "answer": answer, "ms": round((time.perf_counter() - began) * 1000),
                        "in": msg.usage.input_tokens, "out": msg.usage.output_tokens, "stop": msg.stop_reason}
        with open(J.CACHE, "a") as f:
            f.write(json.dumps(J.cache[key]) + "\n")
    n = J.cache[key]["answer"]
    if n is None or not (1 <= n <= len(shown)):
        return None
    return shown[n - 1]


def grouping_accuracy(groups, events):
    """loghub GA: a line is right if its group has exactly its event's lines."""
    by_group, by_event = defaultdict(set), defaultdict(set)
    for i, (g, e) in enumerate(zip(groups, events)):
        by_group[g].add(i)
        by_event[e].add(i)
    right = sum(1 for i, (g, e) in enumerate(zip(groups, events)) if by_group[g] == by_event[e])
    impure = sum(1 for lines in by_group.values() if len({events[i] for i in lines}) > 1)
    split = sum(1 for lines in by_event.values() if len({groups[i] for i in lines}) > 1)
    return right, len(events), len(by_group), impure, split


def main():
    db = psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)
    db.execute(SCHEMA)
    db.close()
    names = sorted(d for d in os.listdir(ROOT) if os.path.isfile(os.path.join(ROOT, d, f"{d}_2k.log_structured.csv")))
    with ThreadPoolExecutor(16) as pool:
        results = list(pool.map(run_system, names))

    out = [x for r in results for x in r[1]]
    calls = sum(r[2] for r in results)
    fp = sum(w == "KNOWN" and v == "NEW" for w, v in out)
    fn = sum(w == "NEW" and v == "KNOWN" for w, v in out)
    print(f"streamed {len(out)} lines; {sum(w == 'NEW' for w, _ in out)} are the first sighting of an event\n")
    print(f"{'setup':34}{'calls':>7}{'false alarms':>14}{'missed new':>12}{'accuracy':>10}")
    print(f"{'evolving groups (char3 + Claude)':34}{calls:>7}{fp:>14}{fn:>12}{(len(out) - fp - fn) / len(out):>10.4f}")

    print("\nGROUPING vs LOGHUB LABELS (all 2,000 lines per system)\n")
    print(f"{'system':12}{'events':>8}{'groups':>8}{'GA':>7}{'impure':>8}{'split':>7}{'drain3 GA':>11}{'regex GA':>10}")
    tot = Counter()
    for name, _, _, line_group, events, _ in results:
        right, n, ng, impure, split = grouping_accuracy(line_group, events)
        train, test = load(name)
        rows = train + test
        d_right = grouping_accuracy(drain_groups(rows), events)[0]
        r_right = grouping_accuracy([mask(r["Content"]) for r in rows], events)[0]
        ne = len(set(events))
        print(f"{name:12}{ne:>8}{ng:>8}{right / n:>7.2f}{impure:>8}{split:>7}{d_right / n:>11.2f}{r_right / n:>10.2f}")
        for k, v in (("right", right), ("n", n), ("events", ne), ("groups", ng), ("impure", impure),
                     ("split", split), ("d", d_right), ("r", r_right)):
            tot[k] += v
    n = tot["n"]
    print(f"{'TOTAL':12}{tot['events']:>8}{tot['groups']:>8}{tot['right'] / n:>7.2f}{tot['impure']:>8}{tot['split']:>7}"
          f"{tot['d'] / n:>11.2f}{tot['r'] / n:>10.2f}")
    print("  impure = groups holding 2+ labelled events (crept or wrongly joined); split = events spread over 2+ groups")

    print("\nPOSTGRES QUERY TIME (per query)\n")
    for label, ts in TIMINGS.items():
        ts = sorted(ts)
        print(f"  {label:16} n={len(ts):>6}  median {ts[len(ts) // 2] * 1000:6.2f} ms  p90 {ts[int(len(ts) * 0.9)] * 1000:6.2f} ms")
    J.cache = {k: v for k, v in J.cache.items() if k.startswith("groups|")}
    J.cost_and_time()


if __name__ == "__main__":
    main()
