# fuzzy: the patterns service with fuzzy matching instead of an encoder

A new folder. **Nothing outside it was changed**, including `ml/patterns/`.
It imports `patterns/` for masking, sources and Drain3 templating, and uses them as they are.

- Same API, request and response shape as `patterns/` (`POST /v1/patterns`, learn/check, deterministic body with a fingerprint).
- Compares templates with rapidfuzz word-level edit distance (`fuzzy_match.py`). There is no model and no pgvector.
- Memory lives in its own plain table, `ml_fuzzy_patterns`.
- Variant when similarity >= 0.80 (`FUZZY_VARIANT_THRESHOLD`). The threshold was picked before the evaluation and not tuned on it.

Run (shares `../patterns/.env` for DATABASE_URL and PATTERNS_API_KEY):

    set -a; . ../patterns/.env; set +a; .venv/bin/uvicorn fuzzy_app:app --port 7821
    .venv/bin/python compare.py

Results: COMPARISON.md.
