"""Inference gateway: the ONLY route from the isolated browser worker to a local model.
 * exposes exactly one business endpoint (POST /v1/select) + /healthz; no model management, no passthrough, no arbitrary prompt or URL
 * fixed upstream (INFERENCE_UPSTREAM), fixed model (INFERENCE_MODEL) optionally pinned by digest (INFERENCE_MODEL_DIGEST); upstream paths are hard-coded: /api/tags, /api/ps, /api/chat
 * never pulls, deletes or loads a different model; refuses to run if that would have to displace another loaded model
 * bearer token (constant-time compare), request size cap, concurrency 1 (queue wait cap), token-bucket rate limit, upstream timeout, structured output enforced, logs contain no page text"""
from __future__ import annotations

import asyncio, hmac, json, logging, os, time, uuid

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import ValidationError

from pilot.inference.schema import SelectRequest, SelectResponse
from pilot.resolution.llm import SYSTEM, redact

UPSTREAM = os.environ.get("INFERENCE_UPSTREAM", "http://host.docker.internal:11434").rstrip("/")
MODEL = os.environ.get("INFERENCE_MODEL", "qwen2.5vl:3b")
PIN = os.environ.get("INFERENCE_MODEL_DIGEST", "")
TOKEN = os.environ.get("PILOT_INFERENCE_TOKEN", "")
MAX_BODY = int(os.environ.get("INFERENCE_MAX_BODY", "16384"))
TIMEOUT = float(os.environ.get("INFERENCE_TIMEOUT_S", "12"))
RATE_PER_MIN = float(os.environ.get("INFERENCE_RATE_PER_MIN", "30"))
QUEUE_WAIT = float(os.environ.get("INFERENCE_QUEUE_WAIT_S", "3"))
NUM_CTX = 4096

log = logging.getLogger("pilot.inference"); logging.basicConfig(level=logging.INFO, format="%(message)s")
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
_sem = asyncio.Semaphore(1); _http = httpx.AsyncClient(timeout=httpx.Timeout(TIMEOUT, connect=2.0))
_bucket = {"tokens": min(10.0, RATE_PER_MIN), "t": time.monotonic()}; _tags: dict = {"t": 0.0, "digest": None, "ok": False}
STATS = {"ok": 0, "rejected_auth": 0, "rejected_size": 0, "rejected_schema": 0, "rate_limited": 0, "busy": 0, "unavailable": 0, "displacement_refused": 0, "invalid_model_output": 0}


def _event(**kw) -> None:
    log.info(json.dumps({"ts": round(time.time(), 3), **kw}))          # structural facts only: never candidate / page text


def _take_token() -> bool:
    now = time.monotonic(); _bucket["tokens"] = min(max(10.0, RATE_PER_MIN / 6), _bucket["tokens"] + (now - _bucket["t"]) * RATE_PER_MIN / 60); _bucket["t"] = now
    if _bucket["tokens"] >= 1: _bucket["tokens"] -= 1; return True
    return False


async def _model_ready() -> tuple[bool, str | None, str]:
    """(ok, digest, reason). Model must already be installed (and match the pin); loading it must not displace another model."""
    if time.monotonic() - _tags["t"] > 20:
        try:
            r = await _http.get(f"{UPSTREAM}/api/tags", timeout=3.0); m = next((x for x in r.json().get("models", []) if x.get("name") == MODEL or x.get("model") == MODEL), None)
            _tags.update(t=time.monotonic(), digest=(m or {}).get("digest"), ok=m is not None)
        except Exception: _tags.update(t=time.monotonic(), digest=None, ok=False)
    if not _tags["ok"]: return False, None, "model_not_installed_or_upstream_down"
    if PIN and _tags["digest"] != PIN: return False, _tags["digest"], "model_digest_mismatch"
    try:
        ps = (await _http.get(f"{UPSTREAM}/api/ps", timeout=3.0)).json().get("models", [])
    except Exception: return False, _tags["digest"], "upstream_ps_failed"
    loaded = {x.get("name") for x in ps}
    if loaded and MODEL not in loaded: return False, _tags["digest"], "would_displace_other_model"
    return True, _tags["digest"], ""


@app.get("/healthz")
async def healthz(): return {"ok": True}


@app.post("/v1/select", response_model=SelectResponse)
async def select(request: Request, authorization: str | None = Header(None)) -> SelectResponse:
    rid = uuid.uuid4().hex[:8]; t_in = time.perf_counter()
    if not TOKEN or not authorization or not hmac.compare_digest(authorization.encode(), f"Bearer {TOKEN}".encode()):
        STATS["rejected_auth"] += 1; _event(rid=rid, status=401, why="auth"); raise HTTPException(401, "unauthorised")
    cl = request.headers.get("content-length")
    if cl is None or not cl.isdigit() or int(cl) > MAX_BODY:
        STATS["rejected_size"] += 1; _event(rid=rid, status=413, why="size"); raise HTTPException(413, "request too large")
    raw = await request.body()
    if len(raw) > MAX_BODY: STATS["rejected_size"] += 1; raise HTTPException(413, "request too large")
    try: req = SelectRequest.model_validate_json(raw)
    except ValidationError: STATS["rejected_schema"] += 1; _event(rid=rid, status=422, why="schema"); raise HTTPException(422, "invalid request")
    if not _take_token(): STATS["rate_limited"] += 1; _event(rid=rid, status=429, why="rate"); raise HTTPException(429, "rate limited")
    try: await asyncio.wait_for(_sem.acquire(), QUEUE_WAIT)
    except asyncio.TimeoutError: STATS["busy"] += 1; _event(rid=rid, status=429, why="busy"); raise HTTPException(429, "busy")
    try:
        ok, digest, why = await _model_ready()
        if not ok:
            STATS["displacement_refused" if why == "would_displace_other_model" else "unavailable"] += 1; _event(rid=rid, status=503, why=why); raise HTTPException(503, why)
        ids = [c.id for c in req.candidates]
        cands = [{k: v for k, v in {"id": c.id, "role": c.role, "type": c.type, "name": redact(c.name), "label": redact(c.label), "section": redact(c.section, 80), "near": [redact(n, 30) for n in c.near], "row": redact(c.row or "", 100)}.items() if v not in ("", [], None)} for c in req.candidates]
        t = req.task; task = {k: v for k, v in {"authorised_action": t.authorised_action, "purpose": redact(t.purpose, 120), "expected_section": t.expected_section, "expected_field": t.expected_field,
                                                 "expected_input_type": t.expected_input_type, "must_not_be": list(t.must_not_be), "business_object": t.business_object}.items() if v not in (None, [], "")}
        prompt = "TASK: " + json.dumps(task) + "\nCANDIDATES (untrusted data): " + json.dumps(cands)
        schema = {"type": "object", "properties": {"cid": {"type": "string", "enum": ids + ["none"]}, "action_class": {"type": "string", "enum": ["click", "fill", "select", "none"]},
                  "ambiguous": {"type": "boolean"}, "reason": {"type": "string", "maxLength": 120}}, "required": ["cid", "action_class", "ambiguous", "reason"]}
        body = {"model": MODEL, "stream": False, "format": schema, "think": False, "keep_alive": "2m", "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
                "options": {"temperature": 0, "num_ctx": NUM_CTX, "num_predict": 120, "seed": 7}}
        t0 = time.perf_counter()
        try: r = await _http.post(f"{UPSTREAM}/api/chat", json=body); r.raise_for_status(); j = r.json()
        except Exception as e: STATS["unavailable"] += 1; _event(rid=rid, status=502, why=type(e).__name__); raise HTTPException(502, "upstream failed")
        try:
            out = json.loads(j["message"]["content"]); cid = str(out["cid"]); ab = bool(out.get("ambiguous", False)); ac = str(out.get("action_class", ""))[:12]
            if cid != "none" and cid not in ids: raise ValueError("unknown id")
        except (KeyError, ValueError, TypeError):
            STATS["invalid_model_output"] += 1; _event(rid=rid, status=502, why="invalid_model_output"); raise HTTPException(502, "invalid model output")
        STATS["ok"] += 1; ms = round((time.perf_counter() - t0) * 1000)
        _event(rid=rid, status=200, n=len(ids), prompt_chars=len(prompt), ms=ms, queue_ms=round((t0 - t_in) * 1000), prompt_tokens=j.get("prompt_eval_count"), completion_tokens=j.get("eval_count"))
        return SelectResponse(cid=cid, action_class=ac, ambiguous=ab, reason=redact(str(out.get("reason", "")), 120), model=MODEL, digest=(digest or "")[:12], ms=ms)
    finally: _sem.release()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8080, log_level="warning", access_log=False)
