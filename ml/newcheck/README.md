# newcheck: is this log line new, or seen before?

A small HTTP service. Send it a window of an account's logs (or a connection
to read them from) and it answers, for every distinct log template in that
window, **new** or **seen**, with how it decided and every Claude call it made.

It is meant to be called on a schedule (every 1–60 minutes per account), not
once per log line. One request per window; Claude is only asked about the few
templates the cheap matcher is unsure of.

```
log lines ──mask──> templates ──exact match in Postgres?──yes──> its verdict
                                      │ no
                                      ▼
                         pg_trgm: 20 nearest stored templates
                         char 3-gram cosine to each, take the best
                                      │
              ≥ 0.95 ─────────────────┼──────────────── < 0.75
       verdict of nearest      0.75 – 0.95: unsure           new
                                      ▼
                    Claude, shown the 20 nearest *seen* templates:
                    "same event or NEW?"  -> seen | new
```

Every verdict is stored, so the next window answers the same template with
an exact lookup (0.6 ms) instead of a Claude call. Templates judged **new** stay
in a "new cache" for 24 hours, then become **seen**: new today, normal tomorrow.

## Quickstart

Needs Python 3.11+, a Postgres 14+ you can `CREATE EXTENSION pg_trgm` in
(a stock `postgres:16` image works, pgvector is not needed), and an Anthropic
API key.

```bash
cd ml/newcheck
python -m venv .venv && .venv/bin/pip install -r requirements.txt

cat > .env <<'EOF'
DATABASE_URL=postgresql://user:pass@localhost:5432/db
NEWCHECK_API_KEY=pick-a-long-random-string
ANTHROPIC_API_KEY=sk-ant-...
EOF

set -a; . ./.env; set +a
.venv/bin/uvicorn app:app --port 7822
curl localhost:7822/health
```

The service imports three files from sibling folders, unchanged:
`../patterns/sources.py` (reading logs), `../regex/sre_mask.py` (masking) and
`../regex/matchers.py` (similarity). `app.py` puts those folders on the path,
so run it from inside `ml/newcheck`.

### Docker

Build from `ml/` so the sibling folders are in the context:

```bash
cd ml
docker build -f newcheck/Dockerfile -t rg-newcheck .
docker run --rm -p 7822:7822 --env-file newcheck/.env rg-newcheck
```

The image is ~530 MB, has no model files and needs ~150 MB of RAM.

### Try it with inline lines

```bash
K=$NEWCHECK_API_KEY
# 1. Learn: store a window as "seen". Do this once before the first check.
curl -s localhost:7822/v1/check -H "X-Api-Key: $K" -H 'content-type: application/json' -d '{
  "org_id": "demo", "mode": "learn",
  "source": {"type": "lines", "lines": [
    {"message": "payment 4412 authorised for user 77 in 120ms", "service": "payments"},
    {"message": "cache miss for key session:abc123", "service": "web"}]}}'

# 2. Check: what in this window is new?
curl -s localhost:7822/v1/check -H "X-Api-Key: $K" -H 'content-type: application/json' -d '{
  "org_id": "demo", "mode": "check",
  "source": {"type": "lines", "lines": [
    {"message": "payment 5555 authorised for user 12 in 98ms", "service": "payments"},
    {"message": "payment 5555 declined for user 12 in 98ms: insufficient funds", "service": "payments"},
    {"message": "cache miss for key session:zz9", "service": "web"}]}}'
```

Here the first line is `exact_seen`. "declined" scores 0.73 against "authorised"
and comes back `new` (`algorithm_nothing_close`). The session key is unsure
(0.88), so it goes to Claude, which answers KNOWN (`claude_seen`).

## API

All endpoints except `/health` need the `X-Api-Key` header to equal
`NEWCHECK_API_KEY`. Connection credentials travel in each request, are used
for that request only and are never stored or logged.

### `POST /v1/check`

```jsonc
{
  "org_id": "acct_123",          // required; memory is kept per org_id + project
  "project": "grafana",          // optional, default "default"
  "mode": "check",               // "learn" stores everything as seen; "check" judges
  "window": {"start": 1798257480, "end": 1798257600},  // unix seconds; default: last 5 min
  "limit": 20000,                // most lines read (capped by the service)
  "source": { ... }              // where the lines come from, see below
}
```

`source` is one of:

| type | fields | notes |
|---|---|---|
| `grafana` | `url`, `token`, `loki_uid`?, `query` | Loki through Grafana's data-source proxy, with a service-account token |
| `loki` | `url`, `token`?, `user`?, `tenant`?, `query` | Loki directly; `user`+`token` is basic auth (Grafana Cloud) |
| `file` | `path`, `service`? | a file on the service's own disk (JSON, CSV or plain text) |
| `lines` | `lines`: `[{"message", "service"?, "level"?}]` or strings | inline, for tests |

Service and level come from labels (`service_name`, `service`, `app`, …;
`detected_level`, `level`, …) or the line itself. Templates are only ever
compared within the same service and level.

**Response, `mode: "check"`**:

```jsonc
{
  "mode": "check",
  "window": {"start": 1798257480, "end": 1798257600},
  "took_ms": 343,
  "settings": {"matcher": "char_3gram", "threshold": 0.85, "band": 0.1,
               "claude_model": "claude-haiku-5-5", "neighbours": 20,
               "max_claude_calls": 40, "new_ttl_hours": 24,
               "mask_version": "sre-v1", "service_version": "0.1.0"},
  "summary": {
    "lines": 436, "templates": 14, "seen": 13, "new": 1, "new_lines": 103,
    "paths": {"exact_seen": 12, "algorithm_close_to_seen": 1, "algorithm_nothing_close": 1},
    "claude_calls": 0, "claude_tokens_in": 0, "claude_tokens_out": 0, "claude_cost_usd": 0,
    "expired_to_seen": 0,              // new-cache rows promoted to seen in this request
    "stored": {"seen": 36, "new": 1}   // this org+project's memory after the request
  },
  "templates": [                       // new first, then by line count
    {
      "service": "orders", "level": "error",
      "template": "Exception on /orders [POST]",
      "example": "Exception on /orders [POST]",   // one raw line, first 400 chars
      "lines": 103,
      "verdict": "new",                          // "new" | "seen"
      "path": "algorithm_nothing_close",         // see the table below
      "score": 0.0976,                           // best char 3-gram score, null on exact match
      "nearest": "order <ID> failed: <URL> returned 500",
      "claude": null                             // or the call, below
    }
  ]
}
```

When Claude was asked, `claude` holds the whole call:

```jsonc
{"model": "claude-haiku-5-5", "answer": "KNOWN", "stop": "end_turn",
 "ms": 1753, "tokens_in": 682, "tokens_out": 175, "cost_usd": 0.00016,
 "candidates": 20,
 "prompt": "You are an SRE checking whether ... KNOWN or NEW.",
 "reply": "The incoming line uses the same log statement ... KNOWN"}
```

On an API error, `answer` is null, `error` names the exception and the
template is treated as new (`claude_failed_new`).

**`path` values:**

| path | meaning |
|---|---|
| `exact_seen` / `exact_new` | identical template already stored (seen, or in the new cache) |
| `algorithm_close_to_seen` / `algorithm_close_to_new` | best score ≥ threshold + band; takes the nearest one's verdict |
| `algorithm_nothing_close` | best score < threshold − band, or nothing stored for this service and level |
| `nothing_seen_to_compare` | unsure, but only new-cache rows are near; no seen template to show Claude |
| `claude_seen` / `claude_new` | unsure; Claude decided |
| `claude_failed_new` | unsure; the Claude call failed, treated as new |
| `unsure_no_budget` | unsure, but this request already made `MAX_CLAUDE_CALLS` calls |

**Response, `mode: "learn"`:** the same `mode`, `window`, `settings` and
`took_ms`, with `summary: {lines, templates, added, stored}` and no `templates`.

The `X-Took-Ms` response header repeats `took_ms`.

### `POST /v1/forget`

`{"org_id": "...", "project": "..."}` deletes that memory. Returns `{"ok": true, "forgotten": n}`.

### `GET /health`

`{"ok": true, "settings": {...}, "claude_key": true}`. No key needed.

### Errors

| status | when |
|---|---|
| 400 | missing `org_id`, bad `mode`, `window.start >= window.end`, or the source can't be read (`"source: ..."`, safe to show) |
| 401 | missing or wrong `X-Api-Key` |
| 503 | `NEWCHECK_API_KEY` is not set on the service |

## Configuration

Everything is read once from the environment (`config.py`).

| variable | default | |
|---|---|---|
| `MATCHER` | `char_3gram` | any key of `regex/matchers.py` `THRESHOLDS`: `char_3gram`, `word_ngram`, `fuzzy_edit`, `fuzzy_set`, `tfidf` (`encoder` needs fastembed, not in the image) |
| `CLAUDE_MODEL` | `claude-haiku-5-5` | the model asked when unsure |
| `CLAUDE_EFFORT` | `medium` | `output_config.effort` |
| `BAND` | `0.10` | half-width of the unsure band around the matcher's threshold |
| `NEIGHBOURS` | `20` | stored templates pulled per lookup and shown to Claude |
| `MAX_CLAUDE_CALLS` | `40` | per request; protects against a burst of new logs |
| `CLAUDE_WORKERS` | `8` | parallel Claude calls |
| `NEW_TTL_HOURS` | `24` | how long a template stays "new" |
| `DATABASE_URL` | – | Postgres; the service creates `pg_trgm` and one table |
| `NEWCHECK_API_KEY` | – | required |
| `ANTHROPIC_API_KEY` | – | required for the unsure path |

Changing `MATCHER` or the thresholds changes verdicts. Each response names the
settings it was made with, so stored responses stay explainable.

### Storage

One table, `ml_newcheck_templates`, unique on
`(org_id, project, service, level, template)`, with a GIN `gin_trgm_ops`
index on `template`. Columns: `verdict` (seen|new), `path`, `score` and
`nearest` (as first decided), `lines` (running count), `first_seen`,
`last_seen` and `expires_at` (new rows only).

## Calling it on a schedule

The intended caller asks once per interval per account:

1. The first run is `learn` over the last hour, so there is a baseline.
2. Every run after that is a `check` of one interval. Align windows to the
   clock (`end = floor((now - 60) / interval) * interval`) and stop a minute
   back, so the newest, still-indexing minute isn't missed.
3. Keep the raw response. It is the audit trail of what was flagged and why.

Do **not** run a `check` against an empty memory: everything would come back
new and sit in the new cache for a day. Learn first.

## Benchmarks

### Accuracy (loghub, 16 systems, 32,000 labelled lines)

Setup: for each system, 80% of the lines are history and 20% (6,400 lines,
572 of them a truly new event) arrive one by one. Ground truth is loghub's
labelled EventId. Scripts and full tables are in `../regex/`.

| setup | Claude calls | false alarms | missed new | accuracy |
|---|---|---|---|---|
| Claude on every unmatched template | 668 | 43 | 8 | 0.9920 |
| char 3-gram alone, no Claude | 0 | 34 | 93 | 0.9802 |
| char 3-gram ±0.10 → Claude | 400 | 25 | 7 | 0.9950 |
| **char 3-gram ±0.10 → Claude + new cache (this service)** | **345** | **24** | **8** | **0.9950** |

The same gate with other matchers (±0.10, no cache): encoder 517 calls /
0.9948, fuzzy set 332 / 0.9938, fuzzy edit 380 / 0.9917, word n-gram 111 /
0.9895. char 3-gram gave the best accuracy for the calls (`SPLIT_GATE_RESULTS.txt`).

How the 6,400 lines were decided in the chosen setup: exact seen 5,417 ·
exact new 315 · Claude seen 293 · nothing close 160 · close to seen 102 ·
close to the new cache 61 · Claude new 52.

### Latency and cost

| step | time |
|---|---|
| mask one line | ~30 µs |
| exact lookup in Postgres | median 0.6 ms, p90 2.9 ms |
| pg_trgm top 20 + char 3-gram scoring | median 4.2 ms, p90 6.9 ms |
| one Claude call (Haiku 5.5) | median 1.6 s, p90 3.8 s |

Claude cost on Haiku 5.5: about $0.27 per 1,000 calls (~1,100 input, ~320 output tokens each).

On a live shop (8 services, ~280 lines per 2-minute window, 35 templates learned
from one hour), a quiet window took 165–350 ms with 0 Claude calls. A bad deploy
that crash-looped one service showed up in the first window after it as one new
template (`Exception on /orders [POST]`, 103 lines, char 3-gram 0.10 to its
nearest), with no Claude call needed.

## Known limits

- **The masker over-splits.** `sre_mask` keeps any 3-digit number as a possible
  HTTP status, so `product 112` and `product 116` are different templates. Each
  costs one Claude call (answered KNOWN) and then a stored row. On loghub it
  produces 3,596 templates where 1,363 events are labelled (2.6×). Most of the
  Claude calls go here.
- **Near-twin events** that differ by one word (`authorised` vs `declined`) score
  0.73–0.95 with char 3-grams. Below 0.75 they are correctly new without Claude;
  inside the band, Claude decides. See `../regex/LOGHUB.md` for how often these
  occur in loghub (63 outcome-flip pairs).
- Logs a crashing process never emits can't be flagged. A service that dies
  before its telemetry starts shows up only through its callers' errors.
- One process, synchronous Postgres connections. Fine at minutes-scale intervals.
  It is not a per-line streaming path.
