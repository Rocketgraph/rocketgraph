# AGENTS.md — ml/

Read this before changing anything under `ml/`. It says what each folder is,
what must not change silently, and how to check your work.

## Map

| folder | role | runs as |
|---|---|---|
| `app.py`, `core/`, `connectors/`, `config.py` | original service: Drain3 + Isolation Forest + Half-Space-Trees, port 9020 | `uvicorn app:app` |
| `newcheck/` | **new-or-seen service, the one in use**: mask → exact → char 3-gram → Claude when unsure | `uvicorn app:app --port 7822` from `ml/newcheck` |
| `patterns/` | Drain3 + bge-small encoder verdicts (known / variant / new), pgvector | port 7820 |
| `fuzzy/` | `patterns/` with rapidfuzz instead of the encoder | port 7821 |
| `regex/` | `sre_mask.py` (masker), `matchers.py` (6 similarity functions), benchmark scripts and results | scripts, no server |

`newcheck/` imports `patterns/sources.py`, `regex/sre_mask.py` and
`regex/matchers.py` by adding those folders to `sys.path` (see the top of
`newcheck/app.py`). The Dockerfile copies exactly those files. **If you
rename or move one of them, newcheck breaks.** Update `newcheck/app.py` and
`newcheck/Dockerfile` in the same change.

## Rules

1. **New work goes in a new folder.** Folders here are versions of an idea that
   are compared against each other. Don't edit one folder to serve another's
   needs; import it read-only, as `newcheck/` and `fuzzy/` do.
2. **Anything that changes a verdict is a version change.** This covers the
   masker (`sre_mask.MASK_VERSION`), a threshold (`matchers.THRESHOLDS`),
   `BAND`, the Claude prompt (`newcheck/claude.py`) or the model. Bump the
   version string, rerun the benchmark (below) and put the new numbers in the
   README. Stored templates were made with the old masker. A masker change
   means affected accounts must be forgotten (`POST /v1/forget`) and relearned,
   or old and new templates will never match exactly.
3. **Never `check` against an empty memory.** Every template would come back new
   and be cached as new for 24 hours. Callers learn first. Keep that guard if
   you write a caller.
4. **No per-line Claude calls.** The service is called once per window per
   account. Claude is only for templates in the unsure band, and
   `MAX_CLAUDE_CALLS` caps each request. Don't remove the cap.
5. **Responses are an audit trail.** Callers store them raw and show them to
   people. Keep fields additive: don't rename or drop `summary`, `templates[]`,
   `path`, `verdict`, `score`, `nearest` or `claude.*` without updating every
   caller. A new decision branch needs a new `path` value, documented in
   `newcheck/README.md`.
6. **Secrets.** Each service reads its own `.env` (git-ignored). Never commit
   one, never log a request's `source` (it carries the caller's credentials),
   never print keys. `.env.example` lists the names only. This repo is public.
7. **Write plain code.** Use small functions and sequential `if/elif` decisions,
   with comments that say why. A reviewer must be able to trace one template from
   `group()` to its `path` in `newcheck/check.py` without running it.

## Checking your change

Quick check (no Claude, no Postgres): mask and matcher behaviour.

```bash
cd ml/regex && .venv/bin/python bench.py          # 36 probes; compare with COMPARISON.md
```

Service check (Postgres + key needed):

```bash
cd ml/newcheck && set -a; . ./.env; set +a
.venv/bin/uvicorn app:app --port 7822 &
curl -s localhost:7822/health
# learn + check with inline lines: see the Quickstart in newcheck/README.md.
# Expect: a reworded variable → exact_seen; "declined" vs "authorised" → new;
# a session-key variant → claude_seen.
```

Full benchmark (spends Claude credits on questions not already in the cache;
ask the user first). Needs `LOGHUB_DIR`, `DATABASE_URL` and `ANTHROPIC_API_KEY`:

```bash
cd ml/regex && .venv/bin/python stream_newcache.py
```

The current reference is char 3-gram ±0.10 + new cache: 345 Claude calls,
24 false alarms, 8 missed, accuracy 0.9950 on 6,400 loghub lines. A change that
worsens accuracy, or raises calls without improving it, needs a stated reason.

## Known open problems (not yet fixed; ask before fixing)

- `sre_mask` keeps every 3-digit number as a possible HTTP status. Product ids
  and prices (`product 112`, `549 cents`) become separate templates and cost
  Claude calls. The likely fix: keep 3-digit numbers only next to status words
  (`status`, `HTTP`, `returned`, `code`). Do it as a mask version bump with a
  rerun.
- The masker misses ids joined by `_`, `.` or `-` (`core.114`, `node-104`),
  negative ids (`blk_-…`), and free-text hostnames and usernames.
- `500` vs `502` in otherwise identical errors scores ~0.98 and merges. Whether
  a different status should be "new" is a product decision, not a matcher bug.
