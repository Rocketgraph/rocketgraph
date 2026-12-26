"""Fuzzy matching vs TF-IDF vs the encoder, on the cases TF-IDF was tested on.

Part 1: raw similarity of each pair, every fuzzy method next to the TF-IDF and
encoder scores recorded earlier (patterns/eval.py; the encoder is not run here).
Part 2: the same raw lines through both running services, learn then check.

    .venv/bin/python compare.py     (fuzzy on :7821, encoder service on :7820)
"""
import os
import sys
import time

import httpx

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "patterns"))

import fuzzy_settings  # noqa: E402
from fuzzy_match import METHODS, similarity  # noqa: E402

KNOWN = [
    "payment to cardnet completed for order <ID> after <NUM> attempts",
    "charge <ID> authorised in <DUR>",
    "connection to postgres timed out after <DUR>",
    "cache hit for product <NUM>",
    "order <ID> created for cart <ID> total <FLOAT>",
    "user <ID> logged in from <IP>",
    "GET /product/<NUM> 200 in <DUR>",
]
# (name, template, TF-IDF score, encoder score, wanted verdict). The scores
# are from the earlier runs; logwatch TF-IDF variant at >= 0.8, encoder at >= 0.9.
CASES = [
    ("completed -> failed", "payment to cardnet failed for order <ID> after <NUM> attempts", 0.86, 0.944, "new"),
    ("authorised -> rejected", "charge <ID> rejected in <DUR>", 0.64, 0.903, "new"),
    ("negation added", "user <ID> not logged in from <IP>", 0.88, 0.962, "new"),
    ("reworded timeout", "timeout while connecting to postgres (<DUR>)", 0.43, 0.947, "variant"),
    ("synonym / reorder", "postgres connection timed out after <DUR>", 0.78, 0.995, "variant"),
    ("extra field", "cache hit for product <NUM> region <ID>", 0.97, 0.920, "variant"),
    ("unmasked sku", "cache hit for product skuabc123", 0.95, 0.848, "variant"),
    ("500 vs 200", "GET /product/<NUM> 500 in <DUR>", 1.00, 0.912, "new"),
    ("new path", "GET /checkout/<NUM> 200 in <DUR>", 0.66, 0.909, "new"),
]


def say(score, threshold):
    return "variant" if score >= threshold else "new"


def part1():
    t = fuzzy_settings.VARIANT_THRESHOLD
    print(f"PART 1  raw pair similarity (fuzzy variant at >= {t}, TF-IDF >= 0.8, encoder >= 0.9)\n")
    head = "".join(f"{m:>12}" for m in METHODS)
    print(f"{'case':24}{'want':>8}{head}{'tfidf':>8}{'encoder':>9}")
    right = {m: 0 for m in METHODS} | {"tfidf": 0, "encoder": 0}
    for name, template, tfidf, enc, want in CASES:
        cells = ""
        for m in METHODS:
            s = max(similarity(template, k, m) for k in KNOWN)
            ok = say(s, t) == want
            right[m] += ok
            cells += f"{s:>10.3f}{' ' if ok else '✗'} "
        right["tfidf"] += say(tfidf, 0.8) == want
        right["encoder"] += say(enc, 0.9) == want
        cells += f"{tfidf:>7.2f}{' ' if say(tfidf, 0.8) == want else '✗'}"
        cells += f"{enc:>8.3f}{' ' if say(enc, 0.9) == want else '✗'}"
        print(f"{name:24}{want:>8}{cells}")
    print(f"\n{'right out of 9':32}" + "".join(f"{right[m]:>12}" for m in METHODS)
          + f"{right['tfidf']:>8}{right['encoder']:>9}")
    # Speed of one comparison.
    for m in METHODS:
        n = 20000
        began = time.perf_counter()
        for i in range(n):
            similarity(CASES[i % 9][1], KNOWN[i % 7], m)
        print(f"  {m:10} {(time.perf_counter() - began) / n * 1e6:6.2f} µs per comparison")
    print()


BASELINE = [
    ("payments", "info", "payment to cardnet completed for order ord_{} after {} attempts"),
    ("payments", "info", "charge ch_{} authorised in {}ms"),
    ("orders", "error", "connection to postgres timed out after {}s"),
    ("catalog", "info", "cache hit for product {}"),
    ("auth", "info", "user u_{} logged in from 10.0.{}.4"),
    ("storefront", "info", "GET /product/{} 200 in {}ms"),
]
SECOND = [
    ("payments", "error", "payment to cardnet failed for order ord_{} after {} attempts"),
    ("payments", "error", "charge ch_{} rejected in {}ms"),
    ("auth", "warn", "user u_{} not logged in from 10.0.{}.4"),
    ("orders", "error", "timeout while connecting to postgres ({}s)"),
    ("orders", "error", "postgres connection timed out after {}s"),
    ("catalog", "info", "cache hit for product {} region eu_{}"),
    ("storefront", "info", "GET /product/{} 500 in {}ms"),
    ("storefront", "info", "GET /checkout/{} 200 in {}ms"),
    ("payments", "info", "charge ch_{} authorised in {}ms"),
    # Same level as the success line: the hard case for every method.
    ("payments", "info", "charge ch_{} declined in {}ms"),
]


def lines(spec, n=6):
    out = []
    for service, level, fmt in spec:
        for i in range(n):
            out.append({"service": service, "level": level,
                        "message": fmt.format(f"{4821 + i * 97}a{i}c", 120 + i * 37)})
    return out


def through(url, label):
    h = {"X-Api-Key": os.environ["PATTERNS_API_KEY"]}
    org = "compare-org"
    httpx.post(f"{url}/v1/patterns/forget", json={"org_id": org}, headers=h).raise_for_status()
    httpx.post(f"{url}/v1/patterns", headers=h, timeout=60,
               json={"org_id": org, "mode": "learn", "source": {"type": "lines", "lines": lines(BASELINE)}}).raise_for_status()
    r = httpx.post(f"{url}/v1/patterns", headers=h, timeout=60,
                   json={"org_id": org, "mode": "check", "remember": False,
                         "source": {"type": "lines", "lines": lines(SECOND)}})
    body = r.json()
    return {(p["service"], p["level"], p["template"]): p for p in body["patterns"]}, int(r.headers["X-Took-Ms"])


def part2():
    fz, fz_ms = through("http://127.0.0.1:7821", "fuzzy")
    en, en_ms = through("http://127.0.0.1:7820", "encoder")
    print("PART 2  through the services (mask + Drain3 + same service and level), learn then check\n")
    print(f"{'level':6} {'service':11} {'fuzzy':>15} {'encoder':>15}   template")
    for k in sorted(set(fz) | set(en), key=lambda k: (k[0], k[1], k[2])):
        def cell(d):
            p = d.get(k)
            if not p:
                return "-"
            s = "" if p["similarity"] in (None, 1.0) else f" {p['similarity']:.3f}"
            return p["verdict"] + s
        print(f"{k[1]:6} {k[0]:11} {cell(fz):>15} {cell(en):>15}   {k[2]}")
    print(f"\n  took: fuzzy {fz_ms} ms, encoder {en_ms} ms (60 lines)\n")


if __name__ == "__main__":
    part1()
    part2()
