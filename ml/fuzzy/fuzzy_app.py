"""The fuzzy patterns API: the patterns service with the encoder swapped for
fuzzy string matching. Same request, same response shape, same rules
(known / variant / new, compared within org, project, service and level).

Masking, sources and Drain3 templating come from ../patterns, unchanged.

    POST /v1/patterns        read logs, return a verdict for every pattern
    POST /v1/patterns/forget drop one account's memory
    GET  /health

Run from this folder:  uvicorn fuzzy_app:app --port 7821
"""
import hashlib
import hmac
import json
import logging
import os
import sys
import time
from importlib.metadata import version

# The patterns service's modules, used as they are.
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "patterns"))

from fastapi import FastAPI, Header, HTTPException, Request  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402

import fuzzy_settings  # noqa: E402
import fuzzy_store  # noqa: E402
import settings  # noqa: E402  (patterns/settings.py: database, key, limits)
import sources  # noqa: E402
from fuzzy_match import similarity  # noqa: E402
from mask import MASK_VERSION  # noqa: E402
from pipeline import VERDICT_ORDER, templates  # noqa: E402

SCHEMA = "rg.patterns.fuzzy/v1"
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("fuzzy")
app = FastAPI(title="Rocketgraph fuzzy patterns", version=fuzzy_settings.SERVICE_VERSION)


def versions() -> dict:
    return {
        "service": "fuzzy " + fuzzy_settings.SERVICE_VERSION,
        "mask": MASK_VERSION,
        "drain3": version("drain3"),
        "drain_sim_th": settings.DRAIN_SIM_TH,
        "drain_depth": settings.DRAIN_DEPTH,
        "matcher": "rapidfuzz " + version("rapidfuzz") + " " + fuzzy_settings.FUZZY_METHOD,
        "variant_threshold": fuzzy_settings.VARIANT_THRESHOLD,
        "compare_within": "org_id, project, service, level",
    }


def nearest(candidates: list[dict], template: str) -> dict | None:
    best = None
    for c in candidates:      # already sorted by key, so ties always go the same way
        s = round(similarity(template, c["template"], fuzzy_settings.FUZZY_METHOD), 4)
        if best is None or s > best["similarity"]:
            best = {"key": c["key"], "template": c["template"], "similarity": s}
    return best


def run(request: dict, rows: list[dict]) -> dict:
    org_id = request["org_id"]
    project = request.get("project") or "default"
    mode = request.get("mode") or "check"
    remember = request.get("remember", True)

    patterns = templates(rows)
    with fuzzy_store.connect() as conn:
        known_before = fuzzy_store.count(conn, org_id, project)
        known = fuzzy_store.known_keys(conn, org_id, project, [p["key"] for p in patterns])
        pools: dict[tuple, list[dict]] = {}
        for p in sorted(patterns, key=lambda p: p["key"]):
            if p["key"] in known:
                p.update(verdict="known", similarity=1.0, nearest=None)
                continue
            if mode == "learn":
                p.update(verdict="learned", similarity=None, nearest=None)
                continue
            scope = (p["service"], p["level"])
            if scope not in pools:
                pools[scope] = fuzzy_store.candidates(conn, org_id, project, *scope)
            near = nearest(pools[scope], p["template"])
            if near is None:
                p.update(verdict="new", similarity=0.0, nearest=None)
            else:
                p["similarity"] = near["similarity"]
                p["nearest"] = {"key": near["key"], "template": near["template"]}
                p["verdict"] = "variant" if near["similarity"] >= fuzzy_settings.VARIANT_THRESHOLD else "new"
        if remember:
            fuzzy_store.touch(conn, org_id, project, {p["key"]: p["count"] for p in patterns if p["key"] in known})
            for p in patterns:
                if p["key"] not in known:
                    fuzzy_store.add(conn, org_id, project, p,
                                    p["nearest"]["key"] if p["verdict"] == "variant" else "")

    patterns.sort(key=lambda p: (VERDICT_ORDER[p["verdict"]], p["service"], p["level"], -p["count"], p["key"]))
    summary = {v: sum(1 for p in patterns if p["verdict"] == v) for v in ("new", "variant", "learned", "known")}
    summary["templates"] = len(patterns)
    body = {
        "schema": SCHEMA,
        "request": {"org_id": org_id, "project": project, "mode": mode, "remember": remember,
                    "source": (request.get("source") or {}).get("type"), "window": request.get("window")},
        "versions": versions(),
        "input": {"lines": len(rows), "services": len({r["service"] for r in rows})},
        "memory_before": known_before,
        "summary": summary,
        "patterns": patterns,
    }
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    body["fingerprint"] = "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()
    return body


def check_key(given):
    if not settings.API_KEY:
        raise HTTPException(503, "PATTERNS_API_KEY is not set on the service")
    if not given or not hmac.compare_digest(given, settings.API_KEY):
        raise HTTPException(401, "bad or missing X-Api-Key")


@app.get("/health")
def health():
    return {"ok": True, "versions": versions()}


@app.post("/v1/patterns")
async def patterns_route(request: Request, x_api_key: str | None = Header(None)):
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
    began = time.time()
    try:
        rows = sources.read(body.get("source") or {}, start, end, int(body.get("limit") or settings.MAX_LINES))
    except sources.SourceError as e:
        raise HTTPException(400, f"source: {e}")
    result = run(body, rows)
    took = int((time.time() - began) * 1000)
    log.info("org=%s lines=%d templates=%d new=%d took=%dms", body["org_id"], len(rows),
             result["summary"]["templates"], result["summary"]["new"], took)
    return JSONResponse(result, headers={"X-Took-Ms": str(took)})


@app.post("/v1/patterns/forget")
async def forget(request: Request, x_api_key: str | None = Header(None)):
    check_key(x_api_key)
    body = await request.json()
    org_id = str(body.get("org_id") or "").strip()
    if not org_id:
        raise HTTPException(400, "org_id is required")
    with fuzzy_store.connect() as conn:
        n = fuzzy_store.forget(conn, org_id, body.get("project") or "default")
    return {"ok": True, "forgotten": n}
