"""How often do two *different* events differ by only a word or two?

Uses the LogPAI loghub 2k samples (16 systems, hand-labelled templates).
Two lines with different EventIds are, by the labels, different events.
For every pair of templates in the same system we look at the word-level
edit and count:

  swap1     same length, exactly one word differs, neither side a <*>
  negation  one template is the other with only words inserted, and an
            inserted word is a negation or failure word
  insert    one template is the other with only words inserted (other)
  swap2     same length, exactly two words differ

Then, per method, how many truly different pairs it would call the same
(Drain3 on the raw lines; our regex masker on the raw lines; similarity
methods on the labelled templates at their usual thresholds).

    .venv/bin/python loghub_edges.py [path/to/loghub]
"""
import csv
import re
import difflib
import os
import sys
from collections import Counter, defaultdict
from itertools import combinations

from drain3 import TemplateMiner
from drain3.template_miner_config import TemplateMinerConfig

from matchers import THRESHOLDS, scores, embed
from sre_mask import mask

ROOT = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("LOGHUB_DIR", "loghub")
NEGATION = {"not", "no", "never", "cannot", "can't", "unable", "failed", "fail", "failure",
            "error", "invalid", "refused", "denied", "unknown", "missing", "lost", "without"}
METHODS = ["tfidf", "word_ngram", "char_3gram", "fuzzy_edit", "fuzzy_set", "encoder"]


def load(name):
    path = os.path.join(ROOT, name, f"{name}_2k.log_structured.csv")
    with open(path, newline="", encoding="utf-8", errors="replace") as f:
        rows = list(csv.DictReader(f))
    return rows


def wild(tok):
    return "<*>" in tok


def classify(a, b):
    """Kind of word-level edit between two templates, or None if bigger."""
    x, y = a.split(), b.split()
    if len(x) == len(y):
        if len(x) < 3:
            return None
        diff = [(p, q) for p, q in zip(x, y) if p != q]
        if any(wild(p) or wild(q) for p, q in diff):
            return None              # only the labels' choice of <*> differs
        if len(diff) == 1:
            return "swap1"
        if len(diff) == 2 and len(x) >= 4:
            return "swap2"
        return None
    short, long_ = (x, y) if len(x) < len(y) else (y, x)
    ops = difflib.SequenceMatcher(a=short, b=long_, autojunk=False).get_opcodes()
    if all(op in ("equal", "insert") for op, *_ in ops):
        added = [w for op, i1, i2, j1, j2 in ops if op == "insert" for w in long_[j1:j2]]
        if len(added) > 3 or all(wild(w) for w in added):
            return None
        if any(w.lower().strip(".,:;!") in NEGATION for w in added):
            return "negation"
        return "insert"
    return None


# Word pairs whose swap flips a state or outcome.
OPPOSITES = [("start", "stop"), ("start", "end"), ("starting", "ending"), ("starting", "stopping"),
             ("begin", "end"), ("open", "close"), ("opened", "closed"), ("opening", "closing"),
             ("up", "down"), ("on", "off"), ("true", "false"), ("yes", "no"), ("enabled", "disabled"),
             ("enable", "disable"), ("success", "failure"), ("succeeded", "failed"), ("accepted", "rejected"),
             ("accepted", "failed"), ("acquiring", "releasing"), ("acquire", "release"), ("connected", "disconnected"),
             ("added", "removed"), ("add", "remove"), ("create", "delete"), ("created", "deleted"),
             ("initialization", "finalization"), ("sleep", "wake"), ("onsleep", "onwake"), ("load", "unload"),
             ("lock", "unlock"), ("locked", "unlocked"), ("mount", "unmount"), ("valid", "invalid"),
             ("allowed", "denied"), ("granted", "denied"), ("entering", "exiting"), ("enter", "exit"),
             ("leading", "following"), ("leading", "looking"), ("following", "looking"),
             ("sent", "received"), ("send", "receive"), ("in", "out"), ("min", "max"), ("high", "low"),
             ("before", "after"), ("pass", "fail"), ("passed", "failed"), ("ok", "error"), ("ok", "failed"),
             ("attached", "detached"), ("show", "hide"), ("shown", "hidden"), ("visible", "invisible"),
             ("resume", "suspend"), ("resumed", "suspended"), ("active", "inactive"), ("online", "offline")]
OPPOSITE = {frozenset(p) for p in OPPOSITES}
PREFIXES = ("un", "de", "dis", "in", "non", "re")


def norm(w):
    return re.sub(r"[^a-z0-9]", "", w.lower())


def swap_kind(p, q):
    a, b = norm(p), norm(q)
    if re.search(r"\d", p) and re.search(r"\d", q) and re.sub(r"\d", "", a) == re.sub(r"\d", "", b):
        return "number"
    if frozenset((a, b)) in OPPOSITE or ("true" in a and "false" in b) or ("false" in a and "true" in b):
        return "opposite"
    for x, y in ((a, b), (b, a)):
        for pre in PREFIXES:
            if y == pre + x or (len(x) > 3 and y.startswith(pre) and y[len(pre):].startswith(x[:-1])):
                return "opposite"
        for m, n in OPPOSITES:
            if x.replace(m, n) == y or x.replace(n, m) == y:
                return "opposite"
    return "other word"


def swapped(a, b):
    x, y = a.split(), b.split()
    return [(p, q) for p, q in zip(x, y) if p != q]


def drain_groups(rows):
    """Drain3 at our service settings; returns cluster id per line."""
    cfg = TemplateMinerConfig()
    cfg.drain_sim_th = 0.5
    cfg.drain_depth = 4
    cfg.parametrize_numeric_tokens = False
    miner = TemplateMiner(config=cfg)
    return [miner.add_log_message(r["Content"])["cluster_id"] for r in rows]


def merged_pairs(rows, keys):
    """Pairs of labelled events that share at least one group key."""
    events = defaultdict(set)
    for r, k in zip(rows, keys):
        events[k].add(r["EventId"])
    out = set()
    for ids in events.values():
        out |= {tuple(sorted(p)) for p in combinations(ids, 2)}
    return out


def main():
    names = sorted(d for d in os.listdir(ROOT) if os.path.isfile(os.path.join(ROOT, d, f"{d}_2k.log_structured.csv")))
    totals = Counter()
    per_set = []
    examples = defaultdict(list)
    word_swaps = Counter()
    all_swaps = []
    split = {}
    for name in names:
        rows = load(name)
        tmpl = {}
        lines = Counter()
        level = {}
        for r in rows:
            tmpl[r["EventId"]] = r["EventTemplate"]
            lines[r["EventId"]] += 1
            level.setdefault(r["EventId"], set()).add(r.get("Level") or "")
        ids = sorted(tmpl)
        pairs = list(combinations(ids, 2))

        kinds = {}
        for a, b in pairs:
            k = classify(tmpl[a], tmpl[b])
            if k:
                kinds[(a, b)] = k
        near = set(kinds)

        # Method verdicts: which truly different pairs each one would merge.
        merged = {"drain3": merged_pairs(rows, drain_groups(rows)),
                  "regex": merged_pairs(rows, [mask(r["Content"]) for r in rows])}
        texts = [tmpl[i] for i in ids]
        embed(texts)
        for m in METHODS:
            hit = set()
            for i, a in enumerate(ids):
                s = scores(m, tmpl[a], texts)
                for j, b in enumerate(ids):
                    if j > i and s[j] >= THRESHOLDS[m]:
                        hit.add((a, b))
            merged[m] = hit

        row = {"name": name, "templates": len(ids), "pairs": len(pairs)}
        for k in ("swap1", "negation", "insert", "swap2"):
            row[k] = sum(1 for v in kinds.values() if v == k)
        involved = {e for p in kinds if kinds[p] in ("swap1", "negation") for e in p}
        row["events_hit"] = len(involved)
        row["lines_hit"] = sum(lines[e] for e in involved)
        for m, hit in merged.items():
            row[m] = len(hit)                    # all wrongly merged pairs
            row[m + "_near"] = len(hit & near)   # of which near twins
        split[name] = (len(ids), len({mask(r["Content"]) for r in rows}),
                       len(set(drain_groups(rows))))
        per_set.append(row)
        for k in row:
            if k != "name":
                totals[k] += row[k]
        for (a, b), k in sorted(kinds.items()):
            if k == "swap1":
                p, q = swapped(tmpl[a], tmpl[b])[0]
                sk = swap_kind(p, q)
                kinds[(a, b)] = "swap1:" + sk
                word_swaps[(sk, p, q)] += 1
                all_swaps.append((name, sk, tmpl[a], tmpl[b], lines[a], lines[b],
                                  {m: (a, b) in merged[m] for m in merged}))
            if len(examples[(name, k)]) < 4:
                examples[(name, k)].append((tmpl[a], tmpl[b]))

    cols = ["templates", "swap1", "negation", "insert", "swap2", "events_hit", "lines_hit"]
    print("NEAR-TWIN EVENT PAIRS (different labelled events, tiny word edit)\n")
    print(f"{'dataset':12}" + "".join(f"{c:>11}" for c in cols))
    for r in per_set + [dict(totals, name="TOTAL")]:
        print(f"{r['name']:12}" + "".join(f"{r[c]:>11}" for c in cols))

    print("\nWRONGLY MERGED PAIRS PER METHOD (all / of which near twins)\n")
    ms = ["drain3", "regex"] + METHODS
    print(f"{'dataset':12}" + "".join(f"{m:>14}" for m in ms))
    for r in per_set + [dict(totals, name="TOTAL")]:
        print(f"{r['name']:12}" + "".join(f"{str(r[m]) + ' / ' + str(r[m + '_near']):>14}" for m in ms))

    print("\nGROUPS FOUND vs LABELLED EVENTS (more = over-split)\n")
    print(f"{'dataset':12}{'labelled':>10}{'regex':>10}{'drain3':>10}")
    for n, (a, b, c) in split.items():
        print(f"{n:12}{a:>10}{b:>10}{c:>10}")
    t = [sum(v[i] for v in split.values()) for i in range(3)]
    print(f"{'TOTAL':12}{t[0]:>10}{t[1]:>10}{t[2]:>10}")

    print("\nONE-WORD SWAPS BY KIND, and how many each method merges\n")
    ms = ["drain3", "regex"] + METHODS
    print(f"{'kind':12}{'pairs':>7}" + "".join(f"{m:>12}" for m in ms))
    for sk in ("opposite", "number", "other word"):
        sel = [x for x in all_swaps if x[1] == sk]
        print(f"{sk:12}{len(sel):>7}" + "".join(f"{sum(x[6][m] for x in sel):>12}" for m in ms))

    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "loghub_swaps.tsv"), "w") as f:
        f.write("dataset\tkind\ttemplate_a\ttemplate_b\tlines_a\tlines_b\t" + "\t".join(ms) + "\n")
        for x in all_swaps:
            f.write("\t".join([x[0], x[1], x[2], x[3], str(x[4]), str(x[5])] + [str(int(x[6][m])) for m in ms]) + "\n")

    print("\nOPPOSITE SWAPS (all)\n")
    for x in all_swaps:
        if x[1] == "opposite":
            print(f"  [{x[0]}]  {x[2]}\n  {'':{len(x[0]) + 4}}{x[3]}")

    print("\nEXAMPLES\n")
    for (name, k), ex in sorted(examples.items()):
        if k in ("swap1", "negation", "insert"):
            for a, b in ex[:3]:
                print(f"  [{name} {k}]\n      {a}\n      {b}")


if __name__ == "__main__":
    main()
