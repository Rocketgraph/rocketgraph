# Regex masking + matchers, no Drain3 (2026-12-26, MacBook CPU)

36 probes against 20 normal lines across 13 services (payments, k8s, nginx, AWS, redis, ...).
Thresholds were chosen before the run: TF-IDF 0.80, word n-gram 0.50, char 3-gram 0.85, fuzzy edit 0.80, fuzzy set 0.85, encoder 0.90.

## Accuracy (right / total)

| probe group | exact only | TF-IDF | word n-gram | char 3-gram | fuzzy edit | fuzzy set | encoder |
|---|---|---|---|---|---|---|---|
| same message, new variables → known (masking) | 12/12 | 12/12 | 12/12 | 12/12 | 12/12 | 12/12 | 12/12 |
| rewordings, extra fields, typos → variant | 0/10 | 3/10 | 8/10 | 6/10 | 5/10 | 8/10 | **9/10** |
| something new, same log level → new (hard) | **10/10** | **10/10** | 3/10 | 4/10 | 4/10 | 2/10 | 2/10 |
| something new, new log level → new (easy) | 4/4 | 4/4 | 4/4 | 4/4 | 4/4 | 4/4 | 4/4 |
| **all 36** | 26 | **29** | 27 | 26 | 25 | 26 | 27 |
| best threshold, tuned on this test (optimistic) | – | 30 @0.76 | 30 @0.73 | 31 @0.91 | 27 @0.91 | 31 @0.97 | **32 @0.95** |

## The finding

No similarity threshold separates "worded differently" from "something different happened".
"charge declined" scores 0.94 with the encoder against "charge authorised", and "user logged in successfully" scores 0.87.
Changing one word that flips the meaning looks *more* similar than adding a harmless word, to every method.
- TF-IDF looks best on hard cases only because it scores low on everything: it calls nearly every change "new", including 7 of 10 harmless rewordings.
- The encoder is best at recognising harmless rewordings, and worst at flipped meaning.

## Timings (per log line, warm)

| step | time |
|---|---|
| regex mask | 30 µs |
| compare with known templates: TF-IDF / n-gram / 3-gram / fuzzy / encoder (cached vector) | 31 – 52 µs |
| encoder, embedding a template it has never seen | 18 ms |

Masking 20,000 lines takes about 0.6 s on one core. Each check embeds only templates it has never seen.
