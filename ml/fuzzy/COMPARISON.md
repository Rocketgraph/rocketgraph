# Fuzzy vs TF-IDF vs encoder, measured 2026-12-26 on a MacBook

## 1. Raw pair similarity (9 handmade cases)

Variant at: fuzzy >= 0.80, TF-IDF >= 0.80 (logwatch), encoder >= 0.90. ✗ = wrong verdict.

| case | want | fuzzy word-edit | fuzzy char | fuzzy token-set | TF-IDF | encoder |
|---|---|---|---|---|---|---|
| completed → failed | new | 0.900 ✗ | 0.906 ✗ | 0.939 ✗ | 0.86 ✗ | 0.944 ✗ |
| authorised → rejected | new | 0.800 ✗ | 0.742 | 0.816 ✗ | 0.64 | 0.903 ✗ |
| "not" added | new | 0.857 ✗ | 0.879 ✗ | 1.000 ✗ | 0.88 ✗ | 0.962 ✗ |
| reworded timeout | variant | 0.000 ✗ | 0.273 ✗ | 0.773 ✗ | 0.43 ✗ | 0.947 |
| reordered words | variant | 0.571 ✗ | 0.591 ✗ | 1.000 | 0.78 ✗ | 0.995 |
| extra field | variant | 0.714 ✗ | 0.692 ✗ | 1.000 | 0.97 | 0.920 |
| unmasked sku | variant | 0.800 | 0.710 ✗ | 0.875 | 0.95 | 0.848 ✗ |
| 500 vs 200 | new | 0.800 ✗ | 0.968 ✗ | 0.968 ✗ | 1.00 ✗ | 0.912 ✗ |
| new path | new | 0.800 ✗ | 0.781 | 0.857 ✗ | 0.66 | 0.909 ✗ |
| **right** | | **1/9** | **2/9** | **3/9** | **4/9** | **3/9** |

## 2. Through the full service (mask + Drain3 + same service and level)

| level | service | fuzzy | encoder | template | right? |
|---|---|---|---|---|---|
| warn | auth | new | new | user <ID> not logged in from <IP> | both |
| error | payments | new | new | payment to cardnet failed … | both |
| error | payments | new | new | charge <ID> rejected in <DUR> | both |
| error | orders | new 0.571 | variant 0.993 | postgres connection timed out after <*> | encoder only |
| error | orders | new 0.143 | variant 0.929 | timeout while connecting to postgres <*> | encoder only |
| info | catalog | new 0.714 | variant 0.939 | cache hit for product <HEX> region <*> | encoder only |
| info | storefront | new 0.600 | new 0.817 | GET <*> <*> in <DUR> (500 + /checkout merged by Drain3) | both |
| info | payments | variant 0.800 | variant 0.941 | charge <ID> <*> in <DUR> ("declined" merged into "authorised" by Drain3) | neither |

Fuzzy: 4 of 8 right, with 3 false alarms ("new" for rewordings). Encoder: 7 of 8 right. Both miss "declined" at the same level.

## 3. Real Tidepool traffic (local Loki): learn 6 h, then a 4-minute incident

| template | injected? | fuzzy | encoder |
|---|---|---|---|
| order checkout failed: payment declined by upstream | yes | new | new |
| cardnet timeout after <DUR>, giving up on charge | yes | new | new |
| feature flag new_checkout_banner loaded from config | yes | new 0.000 | new 0.578 |
| retrying cardnet call, attempt <*> of 3 | no (attempt 2 of 3 appeared) | variant 0.857 | variant 0.982 |
| 7 normal templates | no | known | known |

Both caught 3 of 3 with 0 false alarms. Real incidents produce whole new sentences, so they are easy for either method.

## 4. Timings

| | fuzzy | encoder |
|---|---|---|
| one comparison | 0.4 – 1.3 µs | ~2.2 ms per new template to embed, then a pgvector lookup |
| model load at start | none | 7.2 s the first time (download), seconds after |
| 60 test lines, warm | 21 ms | 30 ms |
| 60 test lines, first run | 16 ms | 1,057 ms (embedding templates not cached yet) |
| real learn, 20,000 lines | 1,494 ms | 1,472 ms |
| real check, 535 lines | 243 ms | 183 ms |
| extra RAM / image | ~0 / rapidfuzz 3 MB | ~300 MB / model 67 MB + onnxruntime |

Reading Loki dominates real runs, so the two run at the same speed in practice.
