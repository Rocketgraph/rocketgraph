"""The loghub 2k logs through the regex masker only: how many templates it
finds per system, against the labelled events.

  found      distinct masked templates
  exact      labelled events whose lines form exactly one masked template
             and nothing else shares it (the standard "grouping accuracy",
             counted per event; GA below counts per line)
  split      labelled events spread over 2+ masked templates
  merged     masked templates holding lines from 2+ labelled events

    .venv/bin/python loghub_regex.py [path/to/loghub]
"""
import csv
import os
import sys
from collections import defaultdict

from sre_mask import mask

ROOT = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("LOGHUB_DIR", "loghub")


def main():
    names = sorted(d for d in os.listdir(ROOT) if os.path.isfile(os.path.join(ROOT, d, f"{d}_2k.log_structured.csv")))
    print(f"{'dataset':12}{'labelled':>9}{'found':>7}{'exact':>7}{'split':>7}{'merged':>7}{'GA':>7}   worst split")
    tot = defaultdict(int)
    worst_all = []
    for name in names:
        with open(os.path.join(ROOT, name, f"{name}_2k.log_structured.csv"), newline="", errors="replace") as f:
            rows = list(csv.DictReader(f))
        by_event = defaultdict(set)    # event -> masked templates
        by_mask = defaultdict(set)     # masked template -> events
        lines = defaultdict(list)
        for r in rows:
            m = mask(r["Content"])
            by_event[r["EventId"]].add(m)
            by_mask[m].add(r["EventId"])
            lines[r["EventId"]].append(r["Content"])
        exact = [e for e, ms in by_event.items() if len(ms) == 1 and len(by_mask[next(iter(ms))]) == 1]
        split = [e for e, ms in by_event.items() if len(ms) > 1]
        merged = [m for m, es in by_mask.items() if len(es) > 1]
        ga = sum(len(lines[e]) for e in exact) / len(rows)
        e = max(by_event, key=lambda e: len(by_event[e]))
        tmpl = rows[[r["EventId"] for r in rows].index(e)]["EventTemplate"]
        print(f"{name:12}{len(by_event):>9}{len(by_mask):>7}{len(exact):>7}{len(split):>7}{len(merged):>7}{ga:>7.2f}"
              f"   {len(by_event[e])}x {tmpl[:60]}")
        for k, v in (("labelled", len(by_event)), ("found", len(by_mask)), ("exact", len(exact)),
                     ("split", len(split)), ("merged", len(merged)), ("lines", len(rows)),
                     ("ga_lines", sum(len(lines[x]) for x in exact))):
            tot[k] += v
        worst_all.append((len(by_event[e]), name, tmpl, sorted(by_event[e])[:4]))
    print(f"{'TOTAL':12}{tot['labelled']:>9}{tot['found']:>7}{tot['exact']:>7}{tot['split']:>7}{tot['merged']:>7}"
          f"{tot['ga_lines'] / tot['lines']:>7.2f}")
    print("\nWHY IT SPLITS (worst event per system, first masked forms)\n")
    for n, name, tmpl, ms in sorted(worst_all, reverse=True)[:8]:
        print(f"  {name}: {n} templates for  {tmpl[:90]}")
        for m in ms:
            print(f"      {m[:110]}")


if __name__ == "__main__":
    main()
