"""Regex masking + every matcher, no Drain3. Prints the comparison tables.

    .venv/bin/python bench.py

A probe is judged the way the service judges it:
  1. mask it; if that exact template is already known for the same service
     and level, it is "known" (no matcher involved)
  2. otherwise the matcher compares it with the known templates of the same
     service and level: at or above the threshold "variant", else "new"
"""
import time

from matchers import NAMES, THRESHOLDS, nearest, embed
from sre_mask import mask

# (service, level, raw line): what "normal" looked like.
BASELINE = [
    ("payments", "info", "charge ch_9f2a1c authorised in 182ms for cus_Nf3k2 amount 49.99 USD"),
    ("payments", "info", "payment to cardnet completed for order ord_3c77e0 after 1 attempts"),
    ("payments", "warn", "retrying cardnet call, attempt 1 of 3"),
    ("orders", "error", "connection to postgres timed out after 5s"),
    ("orders", "info", "order ord_3c77e0 created for cart cart_8d1e2f total 112.40"),
    ("catalog", "info", "cache hit for product 1234"),
    ("catalog", "info", "cache miss for product 1234 loaded from db in 12ms"),
    ("auth", "info", "user u_1842 logged in from 10.0.3.17"),
    ("auth", "info", "token refreshed for alice@example.com, expires 2026-12-26T06:11:02Z"),
    ("storefront", "info", '10.1.2.3 - - [26/Dec/2026:05:11:02 +0000] "GET /product/123 HTTP/1.1" 200 5120'),
    ("storefront", "info", "GET /product/123 200 in 12ms"),
    ("k8s", "info", "pod checkout-7f9c8d6b5d-x2k9p started on node ip-10-0-1-5"),
    ("k8s", "warn", "readiness probe failed for pod checkout-7f9c8d6b5d-x2k9p: connection refused"),
    ("infra", "info", "instance i-0d3a59983cf5233ec cpu 42.5% mem 61%"),
    ("jobs", "info", "worker[48213]: processed 1532 jobs, 0 failed"),
    ("gateway", "info", "trace_id=4bf92f3577b34da6a3ce929d0e0e4736 span_id=00f067aa0ba902b7 upstream payments responded in 45ms"),
    ("cache", "info", "redis connection pool size=20 idle=3"),
    ("uploads", "info", "uploaded 3.4MB to s3 bucket in 820ms"),
    ("flags", "info", "feature flag new_checkout_banner enabled"),
    ("catalog", "info", "search index refreshed with 120000 documents in 2.3s"),
]

# (service, level, raw line, expected, kind)
PROBES = [
    # Same message, different variables: the masker alone must make these "known".
    ("payments", "info", "charge ch_77ab21 authorised in 9ms for cus_Q8w2e amount 5.00 USD", "known", "masking"),
    ("orders", "info", "order ord_aa91f0 created for cart cart_1b2c3d total 7.10", "known", "masking"),
    ("catalog", "info", "cache miss for product 98 loaded from db in 1.4s", "known", "masking"),
    ("auth", "info", "user u_7 logged in from 192.168.10.200", "known", "masking"),
    ("auth", "info", "token refreshed for bob.smith+ops@corp.example.io, expires 2027-01-02T00:00:00Z", "known", "masking"),
    ("storefront", "info", '172.16.0.9 - - [27/Dec/2026:23:59:59 +0530] "GET /product/98765 HTTP/1.1" 200 88', "known", "masking"),
    ("k8s", "info", "pod checkout-6d5f7c8b9a-k2j3h started on node ip-10-0-7-201", "known", "masking"),
    ("infra", "info", "instance i-015a356555de49d37 cpu 3% mem 99.1%", "known", "masking"),
    ("jobs", "info", "worker[7]: processed 12 jobs, 3 failed", "known", "masking"),
    ("gateway", "info", "trace_id=0af7651916cd43dd8448eb211c80319c span_id=b7ad6b7169203331 upstream payments responded in 1.2s", "known", "masking"),
    ("cache", "info", "redis connection pool size=100 idle=0", "known", "masking"),
    ("uploads", "info", "uploaded 812KB to s3 bucket in 2s", "known", "masking"),

    # Same meaning, different wording: should be "variant".
    ("orders", "error", "timeout while connecting to postgres (5s)", "variant", "reworded"),
    ("orders", "error", "postgres connection timed out after 7s", "variant", "reworded"),
    ("catalog", "info", "cache hit for product 5678 region eu-west-1", "variant", "extra field"),
    ("auth", "info", "user u_99 logged in successfully from 10.0.3.18", "variant", "extra word"),
    ("payments", "warn", "retrying cardnet call (attempt 2 of 3)", "variant", "punctuation"),
    ("k8s", "warn", "readiness probe failed for pod checkout-6d5f7c8b9a-k2j3h: connection refused by 10.0.4.4:8080", "variant", "extra field"),
    ("jobs", "info", "worker[11]: processed 12 jobs, 0 failed, 0 skipped", "variant", "extra field"),
    ("uploads", "info", "uploaded 1.2MB to s3 bucket assets in 300ms", "variant", "extra word"),
    ("auth", "info", "token refresed for bob@x.io, expires 2027-01-02T00:00:00Z", "variant", "typo"),
    ("catalog", "info", "search index was refreshed: 98000 docs, took 1.9s", "variant", "reworded"),

    # Something different happened, logged at the SAME level as the normal line.
    ("payments", "info", "charge ch_31aa0e declined in 182ms for cus_Nf3k2 amount 49.99 USD", "new", "same level"),
    ("payments", "info", "payment to cardnet failed for order ord_3c77e0 after 3 attempts", "new", "same level"),
    ("auth", "info", "user u_1842 not logged in from 10.0.3.17", "new", "same level"),
    ("storefront", "info", "GET /product/123 500 in 12ms", "new", "same level"),
    ("storefront", "info", "GET /checkout/123 200 in 12ms", "new", "same level"),
    ("k8s", "warn", "readiness probe failed for pod checkout-7f9c8d6b5d-x2k9p: connection reset by peer", "new", "same level"),
    ("flags", "info", "feature flag new_checkout_banner disabled", "new", "same level"),
    ("catalog", "info", "cache miss for product 1234, db unavailable, serving stale", "new", "same level"),
    ("k8s", "info", "pod checkout-7f9c8d6b5d-x2k9p OOMKilled on node ip-10-0-1-5, exit code 137", "new", "same level"),
    ("cache", "info", "redis connection pool exhausted size=20 waiting=57", "new", "same level"),

    # Something different, at a level never seen for that service: easy.
    ("payments", "error", "payment to cardnet failed for order ord_3c77e0 after 3 attempts", "new", "new level"),
    ("orders", "warn", "deadlock detected while inserting order ord_3c77e0, retrying", "new", "new level"),
    ("auth", "error", "jwt signature invalid for token eyJhbGciOi.eyJzdWIiOiIx.SflKxwRJSM", "new", "new level"),
    ("k8s", "error", "pod checkout-7f9c8d6b5d-x2k9p CrashLoopBackOff, exit code 1", "new", "new level"),
]


def known_pool():
    pool: dict[tuple, set] = {}
    for service, level, line in BASELINE:
        pool.setdefault((service, level), set()).add(mask(line))
    return pool


def judge(method, threshold, probe, pool):
    service, level, line = probe[:3]
    t = mask(line)
    templates = pool.get((service, level), set())
    if t in templates:
        return "known", 1.0, t
    if method == "exact" or not templates:
        return "new", 0.0, ""
    score, near = nearest(method, t, list(templates))
    return ("variant" if score >= threshold else "new"), score, near


def main():
    pool = known_pool()
    print("MASKING  (raw line → template, regex only)\n")
    for p in PROBES:
        if p[4] == "masking":
            t = mask(p[2])
            ok = t in pool.get((p[0], p[1]), set())
            print(f"  {'ok ' if ok else 'BAD'} {t}")
    # Warm the encoder so its timing below is the steady state.
    embed([mask(p[2]) for p in PROBES] + [mask(b[2]) for b in BASELINE])

    methods = ["exact"] + NAMES
    rows = {m: [judge(m, THRESHOLDS.get(m, 2.0), p, pool) for p in PROBES] for m in methods}

    print("\nPER PROBE  (verdict and best score; ✗ = wrong)\n")
    print(f"{'kind':12} {'want':8}" + "".join(f"{m:>13}" for m in methods) + "   line")
    for i, p in enumerate(PROBES):
        if p[4] == "masking":
            continue
        cells = ""
        for m in methods:
            v, s, _ = rows[m][i]
            mark = " " if v == p[3] else "✗"
            cells += f"{(v[:3] + ' ' + format(s, '.2f')) if v != 'known' else 'known':>12}{mark}"
        print(f"{p[4]:12} {p[3]:8}{cells}   {p[2][:70]}")

    print("\nSUMMARY  (right / total)\n")
    groups = [("masking", "known, same message new variables"),
              ("variant", "rewordings, extra fields, typos"),
              ("same level", "new, same level as normal (hard)"),
              ("new level", "new, at a new level (easy)")]
    def pick(g):
        return [i for i, p in enumerate(PROBES)
                if (p[4] == g if g in ("masking", "same level", "new level") else p[3] == "variant")]
    print(f"{'':38}" + "".join(f"{m:>12}" for m in methods))
    for g, label in groups:
        idx = pick(g)
        print(f"{label:38}" + "".join(f"{sum(rows[m][i][0] == PROBES[i][3] for i in idx):>9}/{len(idx):<2}" for m in methods))
    print(f"{'ALL':38}" + "".join(f"{sum(rows[m][i][0] == PROBES[i][3] for i in range(len(PROBES))):>9}/{len(PROBES):<2}" for m in methods))

    # The best any threshold could do (tuned on this test, so optimistic).
    print(f"\n{'best possible threshold (tuned on test)':38}", end="")
    for m in methods:
        if m == "exact":
            print(f"{'-':>12}", end="")
            continue
        best = (0, 0)
        for k in range(0, 101):
            t = k / 100
            right = sum(judge(m, t, p, pool)[0] == p[3] for p in PROBES)
            best = max(best, (right, -t))
        print(f"{best[0]:>6}/{len(PROBES)} @{-best[1]:.2f}", end="")
    print()

    print("\nTIMINGS  (per probe: mask + compare with its service's known templates)\n")
    n = 200
    began = time.perf_counter()
    for _ in range(n):
        for p in PROBES:
            mask(p[2])
    print(f"  mask one line         {(time.perf_counter() - began) / (n * len(PROBES)) * 1e6:8.1f} µs")
    for m in NAMES:
        began = time.perf_counter()
        for _ in range(n):
            for p in PROBES:
                judge(m, THRESHOLDS[m], p, pool)
        print(f"  {m:20}  {(time.perf_counter() - began) / (n * len(PROBES)) * 1e6:8.1f} µs  (encoder: vectors cached)")
    import matchers
    matchers._vectors.clear()
    began = time.perf_counter()
    embed([mask(p[2]) for p in PROBES])
    print(f"  encoder, cold embed   {(time.perf_counter() - began) / len(PROBES) * 1e3:8.2f} ms per new template")


if __name__ == "__main__":
    main()
