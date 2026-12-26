"""HTTP executor against a REAL local HTTP server (loopback) - no transport mocks."""
import asyncio, socket, threading, time
import pytest, uvicorn
from fastapi import FastAPI, Response
from fastapi.responses import JSONResponse, RedirectResponse

from pilot.core.errors import ErrorCategory as EC, PilotError
from pilot.integrations.http import ConnectionInfo, HttpExecutor
from pilot.workflows.models import ApiRequestStep

app = FastAPI(); HITS = {"redirect_target": 0}


@app.get("/ok/{x}")
def ok(x: str): return {"name": "n", "n": 1}
@app.get("/missing/{x}")
def missing(x: str): return JSONResponse({"d": 1}, status_code=404)
@app.get("/status/{code}")
def status(code: int): return JSONResponse({"d": 1}, status_code=code)
@app.put("/status/{code}")
def put_status(code: int): return JSONResponse({"d": 1}, status_code=code)
@app.get("/redir/{x}")
def redir(x: str): return RedirectResponse("/target", status_code=302)
@app.get("/target")
def target(): HITS["redirect_target"] += 1; return {"hit": 1}
@app.get("/big/{x}")
def big(x: str): return Response(b"x" * 5000, media_type="application/json")
@app.get("/slow/{x}")
async def slow_get(x: str): await asyncio.sleep(3); return {"ok": 1}
@app.put("/slow/{x}")
async def slow_put(x: str): await asyncio.sleep(3); return {"ok": 1}
@app.get("/text/{x}")
def text_(x: str): return Response("not json", media_type="text/plain")


@pytest.fixture(scope="module")
def server():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=srv.run, daemon=True); t.start()
    for _ in range(100):
        try: socket.create_connection(("127.0.0.1", port), 0.2).close(); break
        except OSError: time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True


def step(method="GET", path="/ok/{x}", **kw):
    d = {"id": "s", "action": "api.request", "connection": "c", "method": method, "path": path, "path_params": {"x": {"literal": "a1"}}, "mutation": "mutating" if method != "GET" else "read_only", **kw}
    if method != "GET": d.update(idempotency={"strategy": "natural_key", "business_key": {"literal": "k"}}, verification_step="v", reconcile=None)
    return ApiRequestStep.model_validate({k: v for k, v in d.items() if k not in ("verification_step", "reconcile", "mutation", "idempotency")})


def conn(base, methods=("GET", "PUT")): return ConnectionInfo("c", "api", base, methods, {})


async def run(base, st, timeout=2.0, **ck):
    ex = HttpExecutor(max_bytes=1000)
    try: return await ex.execute(conn(base, **ck), st, {"input": {}, "steps": {}}, timeout)
    finally: await ex.close()


async def err(base, st, **kw):
    with pytest.raises(PilotError) as e: await run(base, st, **kw)
    return e.value


async def test_success_and_typed_output(server):
    out = await run(server, step(response_fields={"name": "string", "n": "integer"}, output_map={"all": "*", "n": "n"}))
    assert out["n"] == 1 and out["_status"] == 200


async def test_response_type_validation(server):
    assert (await err(server, step(response_fields={"name": "integer"}))).category == EC.INVALID_RESPONSE
    assert (await err(server, step(path="/text/{x}"))).category == EC.INVALID_RESPONSE


async def test_status_classification(server):
    assert (await err(server, step(path="/missing/{x}"))).category == EC.VALIDATION
    for code, cat in ((401, EC.AUTHENTICATION), (403, EC.AUTHORIZATION), (429, EC.RATE_LIMITED), (409, EC.CONFLICT)):
        assert (await err(server, step(path="/status/{x}", path_params={"x": {"literal": str(code)}}))).category == cat


async def test_mutation_failures_are_flagged_possible(server):
    for code in (502, 503, 504, 500):
        e = await err(server, step("PUT", "/status/{x}", path_params={"x": {"literal": str(code)}}))
        assert e.mutation_possible and e.category in (EC.TRANSIENT, EC.UNCERTAIN_OUTCOME)
    e = await err(server, step("PUT", "/status/{x}", path_params={"x": {"literal": "422"}})); assert e.category == EC.REJECTED and not e.mutation_possible


async def test_redirects_are_never_followed(server):
    before = HITS["redirect_target"]
    e = await err(server, step(path="/redir/{x}"))
    assert e.category == EC.POLICY_BLOCKED and HITS["redirect_target"] == before


async def test_response_size_bound(server):
    assert (await err(server, step(path="/big/{x}"))).category == EC.INVALID_RESPONSE


async def test_timeouts_get_vs_put(server):
    g = await err(server, step(path="/slow/{x}"), timeout=1.0); assert g.category == EC.TRANSIENT and not g.mutation_possible
    p = await err(server, step("PUT", "/slow/{x}"), timeout=1.0); assert p.category == EC.UNCERTAIN_OUTCOME and p.mutation_possible


async def test_connection_refused_is_network_and_pre_send():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    e = await err(f"http://127.0.0.1:{port}", step("PUT", "/status/{x}"))
    assert e.category == EC.NETWORK and not e.mutation_possible


async def test_method_not_allowed_on_connection(server):
    assert (await err(server, step("PUT", "/status/{x}"), methods=("GET",))).category == EC.POLICY_BLOCKED


async def test_unsafe_path_parameter(server):
    assert (await err(server, step(path_params={"x": {"literal": "../etc/passwd"}}))).category == EC.VALIDATION
    assert (await err(server, step(path_params={"x": {"literal": "a/b"}}))).category == EC.VALIDATION


async def test_missing_secret_ref_is_authentication_error(server):
    ex = HttpExecutor()
    with pytest.raises(PilotError) as e: await ex.execute(ConnectionInfo("c", "api", server, ("GET",), {"bearer": "NOT_SET_ANYWHERE"}), step(), {"input": {}, "steps": {}}, 2)
    assert e.value.category == EC.AUTHENTICATION; await ex.close()
