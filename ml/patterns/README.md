# patterns: new log pattern detection as a service

A new folder. **Nothing under `ml/` outside this folder was changed.**
It reads `ml/connectors/file.py` as it is, for file sources.

## What it does

`POST /v1/patterns` with an account's log connection. The service:

1. reads the lines itself (Loki through Grafana, Loki direct, a file, or inline lines)
2. masks variables (`mask.py`)
3. builds templates with Drain3, using one fresh miner per service and level
4. compares each template with what this account has stored before, in Postgres with pgvector
5. answers with a verdict for each template: `known`, `variant` (similarity >= 0.90 to a stored template of the same service and level), or `new`

`mode: "learn"` stores templates without judging them. Credentials travel in the request and are never stored or logged.

The response is deterministic. The same request against the same memory gives a byte-identical body. It has sorted lists, no clocks, the settings it used under `versions`, and a `fingerprint` (sha256 of the body).

## How it differs from the existing ml/ code

| existing ml/ | patterns/ |
|---|---|
| credentials set process-wide via `POST /credentials` | credentials per request, never kept |
| `core/mask.py`: misses `ord_3c77e0`, emails, `/product/123` | `mask.py` v2 adds those and keeps 1–3 digit numbers (HTTP 500 vs 200) |
| Drain3 `parametrize_numeric_tokens=True` | off, because masking handles numbers |
| Drain3 over all lines at once | one miner per service and level, so an error is never merged into an info |
| HST / Isolation Forest scoring | not used |
| memory in process | memory in Postgres (`ml_patterns`, pgvector `vector(384)`) |
| no encoder | `BAAI/bge-small-en-v1.5` through fastembed (ONNX, CPU, no torch). Off the shelf, no training |

## Run

    python3.11 -m venv .venv && .venv/bin/pip install -r requirements.txt
    # .env: DATABASE_URL=postgres://... (pgvector installed), PATTERNS_API_KEY=...
    set -a; . ./.env; set +a; .venv/bin/uvicorn app:app --port 7820
    .venv/bin/python eval.py

Docker: `docker build -f patterns/Dockerfile -t rg-patterns .` (run from `ml/`).
