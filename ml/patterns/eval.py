"""Evaluation: the encoder on the cases TF-IDF was tested on.

Part 1 embeds the templates directly and prints the raw similarity next to
the TF-IDF score logwatch gave the same pair (threshold 0.8 there, 0.90 here).

Part 2 sends real-looking raw lines through the running service, the way
Rocketgraph will: learn a baseline, then check a second batch. That adds
masking, Drain3 and the same-level rule on top of the raw similarity.

    .venv/bin/python eval.py            (service on localhost:7820, key in .env)
"""
import os
import sys

import httpx

import encoder
import settings

KNOWN = [
    "payment to cardnet completed for order <ID> after <NUM> attempts",
    "charge <ID> authorised in <DUR>",
    "connection to postgres timed out after <DUR>",
    "cache hit for product <NUM>",
    "order <ID> created for cart <ID> total <FLOAT>",
    "user <ID> logged in from <IP>",
    "GET /product/<NUM> 200 in <DUR>",
]
# (name, template, TF-IDF score logwatch gave it, what should happen)
CASES = [
    ("one-word flip, long line", "payment to cardnet failed for order <ID> after <NUM> attempts", 0.86, "new"),
    ("one-word flip, short line", "charge <ID> rejected in <DUR>", 0.64, "new"),
    ("negation added", "user <ID> not logged in from <IP>", 0.88, "new"),
    ("reworded, same meaning", "timeout while connecting to postgres (<DUR>)", 0.43, "variant"),
    ("synonym", "postgres connection timed out after <DUR>", 0.78, "variant"),
    ("extra field", "cache hit for product <NUM> region <ID>", 0.97, "variant"),
    ("unmasked variable (sku code)", "cache hit for product skuabc123", 0.95, "variant"),
    ("status code change", "GET /product/<NUM> 500 in <DUR>", 1.00, "new"),
    ("new path, same shape", "GET /checkout/<NUM> 200 in <DUR>", 0.66, "new"),
]


def part1():
    t = settings.VARIANT_THRESHOLD
    known_vectors = encoder.embed(KNOWN)
    print(f"PART 1  raw similarity   encoder {settings.ENCODER_MODEL} (variant at >= {t})"
          f"   vs TF-IDF (variant at >= 0.8)\n")
    print(f"{'encoder':>7} {'tfidf':>6}  {'encoder says':13} {'tfidf says':11} {'want':8}  case")
    right_enc = right_tfidf = 0
    for name, template, tfidf, want in CASES:
        v = encoder.embed([template])[0]
        scores = [encoder.similarity(v, k) for k in known_vectors]
        best = max(range(len(scores)), key=lambda i: scores[i])
        enc_says = "variant" if scores[best] >= t else "new"
        tf_says = "variant" if tfidf >= 0.8 else "new"
        right_enc += enc_says == want
        right_tfidf += tf_says == want
        mark = "ok " if enc_says == want else "BAD"
        print(f"{scores[best]:7.3f} {tfidf:6.2f}  {enc_says:13} {tf_says:11} {want:8}  {mark} {name}\n"
              f"{'':30}{template}\n{'':27}vs {KNOWN[best]}")
    print(f"\n  right: encoder {right_enc}/{len(CASES)}, TF-IDF {right_tfidf}/{len(CASES)}\n")


BASELINE = [
    ("payments", "info", "payment to cardnet completed for order ord_{} after {} attempts"),
    ("payments", "info", "charge ch_{} authorised in {}ms"),
    ("orders", "error", "connection to postgres timed out after {}s"),
    ("catalog", "info", "cache hit for product {}"),
    ("auth", "info", "user u_{} logged in from 10.0.{}.4"),
    ("storefront", "info", "GET /product/{} 200 in {}ms"),
]
SECOND = [
    ("payments", "error", "payment to cardnet failed for order ord_{} after {} attempts", "new"),
    ("payments", "error", "charge ch_{} rejected in {}ms", "new"),
    ("auth", "warn", "user u_{} not logged in from 10.0.{}.4", "new"),
    ("orders", "error", "timeout while connecting to postgres ({}s)", "variant"),
    ("orders", "error", "postgres connection timed out after {}s", "variant"),
    ("catalog", "info", "cache hit for product {} region eu_{}", "variant"),
    ("storefront", "info", "GET /product/{} 500 in {}ms", "new"),
    ("storefront", "info", "GET /checkout/{} 200 in {}ms", "new"),
    ("payments", "info", "charge ch_{} authorised in {}ms", "known"),
]


def lines(spec, n=6):
    out = []
    for item in spec:
        service, level, fmt = item[:3]
        for i in range(n):
            a, b = f"{4821 + i * 97}a{i}c", 120 + i * 37
            out.append({"service": service, "level": level, "message": fmt.format(a, b)})
    return out


def part2():
    key = os.environ.get("PATTERNS_API_KEY")
    url = os.environ.get("PATTERNS_URL", "http://127.0.0.1:7820")
    org = "eval-org"
    h = {"X-Api-Key": key}
    httpx.post(f"{url}/v1/patterns/forget", json={"org_id": org}, headers=h).raise_for_status()
    learn = httpx.post(f"{url}/v1/patterns", headers=h, timeout=60,
                       json={"org_id": org, "mode": "learn", "source": {"type": "lines", "lines": lines(BASELINE)}}).json()
    print(f"PART 2  through the service: learned {learn['summary']['learned']} templates, then checked:\n")
    body = {"org_id": org, "mode": "check", "remember": False,
            "source": {"type": "lines", "lines": lines([s[:3] for s in SECOND])}}
    r1 = httpx.post(f"{url}/v1/patterns", headers=h, timeout=60, json=body).json()
    r2 = httpx.post(f"{url}/v1/patterns", headers=h, timeout=60, json=body).json()
    want = {}
    for service, level, fmt, verdict in SECOND:
        want[(service, level)] = want.get((service, level), []) + [verdict]
    print(f"{'sim':>6}  {'verdict':8} {'level':6} {'service':11} template\n{'':24}nearest known (same service and level)")
    for p in r1["patterns"]:
        near = p["nearest"]["template"] if p["nearest"] else "-"
        sim = "" if p["similarity"] is None else f"{p['similarity']:.3f}"
        print(f"{sim:>6}  {p['verdict']:8} {p['level']:6} {p['service']:11} {p['template']}\n{'':24}{near}")
    print(f"\n  summary {r1['summary']}")
    print(f"  same request twice -> identical body: {r1 == r2}  ({r1['fingerprint'][:23]}...)")


if __name__ == "__main__":
    part1()
    if "--no-service" not in sys.argv:
        part2()
