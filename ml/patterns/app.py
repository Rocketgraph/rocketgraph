"""The patterns API.

    POST /v1/patterns        read logs, return a verdict for every pattern
    POST /v1/patterns/forget drop one account's memory (for tests and resets)
    GET  /health             model and settings; no key needed

Run:  uvicorn app:app --host 0.0.0.0 --port 7820
"""
import hmac
import logging
import time

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse

import encoder
import pipeline
import settings
import sources
import store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("patterns")
app = FastAPI(title="Rocketgraph patterns", version=settings.SERVICE_VERSION)


@app.on_event("startup")
def warm_up():
    # Load the model before the first request, not during it.
    encoder.embed(["warm up"])
    log.info("encoder %s ready", settings.ENCODER_MODEL)


def check_key(given: str | None):
    if not settings.API_KEY:
        raise HTTPException(503, "PATTERNS_API_KEY is not set on the service")
    if not given or not hmac.compare_digest(given, settings.API_KEY):
        raise HTTPException(401, "bad or missing X-Api-Key")


@app.get("/health")
def health():
    return {"ok": True, "versions": pipeline.versions()}


@app.post("/v1/patterns")
async def patterns(request: Request, x_api_key: str | None = Header(None)):
    check_key(x_api_key)
    body = await request.json()
    if not str(body.get("org_id") or "").strip():
        raise HTTPException(400, "org_id is required")
    if body.get("mode", "check") not in ("check", "learn"):
        raise HTTPException(400, "mode must be check or learn")
    window = body.get("window") or {}
    end = int(window.get("end") or time.time())
    start = int(window.get("start") or end - 3600)
    if start >= end:
        raise HTTPException(400, "window.start must be before window.end")
    # The response echoes only the window the caller sent. Filling in "now"
    # would make two identical requests give different answers.

    began = time.time()
    try:
        rows = sources.read(body.get("source") or {}, start, end, int(body.get("limit") or settings.MAX_LINES))
    except sources.SourceError as e:
        raise HTTPException(400, f"source: {e}")
    result = pipeline.run(body, rows)
    took = int((time.time() - began) * 1000)
    # Never log the source: it holds the caller's credentials.
    log.info("org=%s lines=%d templates=%d new=%d took=%dms", body["org_id"], len(rows),
             result["summary"]["templates"], result["summary"]["new"], took)
    # Timing goes in a header so the body stays the same for the same input.
    return JSONResponse(result, headers={"X-Took-Ms": str(took)})


@app.post("/v1/patterns/forget")
async def forget(request: Request, x_api_key: str | None = Header(None)):
    check_key(x_api_key)
    body = await request.json()
    org_id = str(body.get("org_id") or "").strip()
    if not org_id:
        raise HTTPException(400, "org_id is required")
    with store.connect() as conn:
        n = store.forget(conn, org_id, body.get("project") or "default")
    return {"ok": True, "forgotten": n}
