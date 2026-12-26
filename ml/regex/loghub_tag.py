"""Hand tags for the one-word swaps loghub_edges.py found (loghub_swaps.tsv).

  flip    the swapped word is a state or outcome: start/stop, fail/success,
          up/down, enabled/disabled, a different failure reason, a role
  value   the same kind of event about a different thing: which daemon,
          interface, driver, axis, config key or HTTP method
  noise   not a real difference (plural, punctuation)
Words are compared lower-cased with punctuation stripped.
"""
import csv
import re
from collections import Counter

FLIP_WORDS = {
    "register", "unregister", "registering", "unregistering", "mdnsregisterinterface", "mdnsderegisterinterface",
    "releasing", "acquiring", "begin", "end", "false", "true", "no", "yes", "enable", "disable",
    "enabled", "disabled", "active", "inactive", "on", "off", "accepted", "failed", "starting", "ending",
    "initialization", "finalization", "onsleep", "onwake", "following", "leading", "looking",
    "actiondown", "actionup", "screenoff", "screenon", "started", "stopped", "paused", "resumed",
    "finished", "destroyed", "spawned", "destroy", "spawn", "created", "shutdown", "startup",
    "creating", "removing", "authenticated", "evaluating", "down", "unreachable", "idle",
    "dhcpack", "dhcpoffer", "could", "did", "reserved", "usable", "password", "none",
}
FLIP_SUBSTR = ("fail", "success", "isoverlapfalse", "isoverlaptrue", "deauth", "wwen", "nullfalse", "nulltrue",
               "visiblefalse", "visibletrue", "expandfalse", "expandtrue")
NOISE = {("dns", "dns!"), ("failure;", "failures;")}


def norm(w):
    return re.sub(r"[^a-z0-9!;]", "", w.lower())


def tag(p, q):
    a, b = norm(p), norm(q)
    if (a, b) in NOISE or (b, a) in NOISE:
        return "noise"
    plain = lambda w: w.replace("!", "").replace(";", "")
    if plain(a) in FLIP_WORDS and plain(b) in FLIP_WORDS:
        return "flip"
    if any(s in a for s in FLIP_SUBSTR) and any(s in b for s in FLIP_SUBSTR):
        return "flip"
    return "value"


rows = list(csv.DictReader(open("loghub_swaps.tsv"), delimiter="\t"))
methods = ["drain3", "regex", "tfidf", "word_ngram", "char_3gram", "fuzzy_edit", "fuzzy_set", "encoder"]
by = {}
per_set = Counter()
for r in rows:
    a, b = r["template_a"].split(), r["template_b"].split()
    p, q = [(x, y) for x, y in zip(a, b) if x != y][0]
    t = tag(p, q)
    r["tag"] = t
    by.setdefault(t, []).append(r)
    if t == "flip":
        per_set[r["dataset"]] += 1
print(f"{'tag':8}{'pairs':>7}" + "".join(f"{m:>12}" for m in methods))
for t in ("flip", "value", "noise"):
    sel = by.get(t, [])
    print(f"{t:8}{len(sel):>7}" + "".join(f"{sum(int(r[m]) for r in sel):>12}" for m in methods))
print("\nflips per dataset:", dict(per_set))
print("\nflip pairs the encoder misses at 0.90 (correctly kept apart):")
for r in by["flip"]:
    if r["encoder"] == "0":
        print("  ", r["dataset"], "|", r["template_a"][:80], "|", r["template_b"][:80])
