"""The new-or-seen API.

    POST /v1/check     {"org_id", "project", "mode": "learn"|"check", "window": {"start", "end"}, "source": {...}}
    POST /v1/forget    {"org_id", "project"}  drop one account's memory
    GET  /health       settings; no key needed

Run:  uvicorn app:app --host 0.0.0.0 --port 7822
"""
import hmac
import logging
import os
import sys
import time

# The log reader and the masker live in sibling folders and are used as they are.
HERE = os.path.dirname(os.path.abspath(__file__))
for sibling in ("patterns", "regex"):
    sys.path.insert(1, os.path.join(os.path.dirname(HERE), sibling))

from fastapi import FastAPI, Header, HTTPException, Request  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402

import check  # noqa: E402
import config  # noqa: E402
import sources  # noqa: E402
import store  # noqa: E402
from matchers import THRESHOLDS  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("newcheck")
app = FastAPI(title="Rocketgraph new-or-seen", version=config.SERVICE_VERSION)

if config.MATCHER not in THRESHOLDS:
    raise SystemExit(f"MATCHER={config.MATCHER!r} is not one of {sorted(THRESHOLDS)}")


def check_key(given):
    if not config.API_KEY:
        raise HTTPException(503, "NEWCHECK_API_KEY is not set on the service")
    if not given or not hmac.compare_digest(given, config.API_KEY):
        raise HTTPException(401, "bad or missing X-Api-Key")


@app.get("/health")
def health():
    return {"ok": True, "settings": check.settings(), "claude_key": bool(config.ANTHROPIC_API_KEY)}


@app.post("/v1/check")
async def run(request: Request, x_api_key: str | None = Header(None)):
    check_key(x_api_key)
    body = await request.json()
    if not str(body.get("org_id") or "").strip():
        raise HTTPException(400, "org_id is required")
    mode = body.get("mode", "check")
    if mode not in ("check", "learn"):
        raise HTTPException(400, "mode must be check or learn")
    window = body.get("window") or {}
    end = int(window.get("end") or time.time())
    start = int(window.get("start") or end - 300)
    if start >= end:
        raise HTTPException(400, "window.start must be before window.end")
    body["window"] = {"start": start, "end": end}

    began = time.time()
    try:
        rows = sources.read(body.get("source") or {}, start, end, int(body.get("limit") or 20000))
    except sources.SourceError as e:
        raise HTTPException(400, f"source: {e}")
    result = check.learn(body, rows) if mode == "learn" else check.check(body, rows)
    took = int((time.time() - began) * 1000)
    result["took_ms"] = took
    s = result["summary"]
    # Never log the source: it holds the caller's credentials.
    log.info("org=%s mode=%s lines=%d templates=%d new=%s claude=%s took=%dms", body["org_id"], mode,
             s["lines"], s["templates"], s.get("new", "-"), s.get("claude_calls", "-"), took)
    return JSONResponse(result, headers={"X-Took-Ms": str(took)})


@app.post("/v1/forget")
async def forget(request: Request, x_api_key: str | None = Header(None)):
    check_key(x_api_key)
    body = await request.json()
    org_id = str(body.get("org_id") or "").strip()
    if not org_id:
        raise HTTPException(400, "org_id is required")
    with store.connect() as conn:
        n = store.forget(conn, org_id, body.get("project") or "default")
    return {"ok": True, "forgotten": n}
