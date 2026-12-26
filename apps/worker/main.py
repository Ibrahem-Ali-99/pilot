"""Isolated execution worker. Holds ONLY pilot_worker DB credentials and the secrets named by connection secret_refs."""
from __future__ import annotations

import asyncio, json, os, signal, socket, sys, uuid
from urllib.parse import urlsplit

import structlog
from sqlalchemy import text

from pilot.connectors import connections
from pilot.core.config import Settings
from pilot.db.engine import make_engine
from pilot.exceptions import recheck
from pilot.execution.coordinator import Coordinator
from pilot.execution.runner import Runner
from pilot.integrations.browser import BrowserRuntime
from pilot.integrations.http import ConnectionInfo, HttpExecutor
from pilot.workflows.models import WorkflowDefinition

structlog.configure(processors=[structlog.processors.add_log_level, structlog.processors.TimeStamper(fmt="iso"), structlog.processors.JSONRenderer()], logger_factory=structlog.PrintLoggerFactory(file=sys.stdout))
log = structlog.get_logger("worker")


def make_hooks(plan: dict, browser: BrowserRuntime):
    """TEST/BENCHMARK ONLY. Active iff PILOT_ENABLE_TEST_HOOKS=1. Terminates THIS process abruptly (os._exit) at a named point,
    once per execution (first claim only), for customers listed in PILOT_TEST_KILL_PLAN {customer_id: point}."""
    if os.environ.get("PILOT_ENABLE_TEST_HOOKS") != "1" or not plan: return {}
    def maybe_kill(point: str, step_id: str, cl):
        if cl is None: return
        want = (plan.get(cl.input.get("customer_id") or cl.input.get("order_id") or cl.input.get("supplier_id")) or "").split("@")     # "point:step[@claim]", claim 1 by default
        if want[0] == f"{point}:{step_id}" and cl.claim_count == int(want[1] if len(want) > 1 else 1):
            log.warning("test_hook_kill", point=point, step=step_id); os._exit(137)
    state = {"cl": None}
    async def before(step_id, cl): state["cl"] = cl; maybe_kill("before", step_id, cl)
    async def after(step_id, cl): state["cl"] = cl; maybe_kill("after_step", step_id, cl)
    async def after_click(point, step_id): maybe_kill("after_click", step_id, state["cl"])
    browser.hook = after_click
    return {"before_mutation": before, "after_mutation": after}


async def main() -> None:
    st = Settings()
    wid = f"{socket.gethostname()}-{uuid.uuid4().hex[:6]}"
    engine = make_engine(st.database_url, pool_size=st.worker_concurrency + 3)
    co = Coordinator(engine, lease_seconds=st.lease_seconds)
    http = HttpExecutor(max_bytes=st.max_response_bytes)
    browser = BrowserRuntime()
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try: asyncio.get_running_loop().add_signal_handler(sig, stop.set)
        except NotImplementedError: pass
    async with engine.connect() as c:                           # the browser may only ever resolve approved destinations
        origins = [r[0] for r in await c.execute(text("SELECT DISTINCT origin FROM approved_origins"))]
    hosts = {h for o in origins if (h := urlsplit(o).hostname)}
    await browser.start(hosts)

    async def gate(cl, step):
        return await connections.for_step(engine, cl.tenant_id, cl.execution_id, step)
    hooks = make_hooks(json.loads(os.environ.get("PILOT_TEST_KILL_PLAN", "{}")), browser)
    log.info("worker_started", worker=wid, concurrency=st.worker_concurrency, hosts=sorted(hosts))
    sem = asyncio.Semaphore(st.worker_concurrency)
    running: set[asyncio.Task] = set()

    async def handle(cl):
        try:
            if cl.claim_count > Runner.MAX_CLAIMS:          # before loading anything: an unloadable definition must end too
                await co.abandon(cl, f"execution re-claimed {cl.claim_count} times (poison or crash loop)")
                return
            async with engine.connect() as c:
                d = (await c.execute(text("SELECT definition FROM workflow_versions WHERE id=:v AND tenant_id=:t"), dict(v=cl.workflow_version_id, t=cl.tenant_id))).scalar_one()
            defn = WorkflowDefinition.model_validate(d)
            async with engine.connect() as c:               # read per execution: connection changes need no restart
                rows = (await c.execute(text("SELECT name,kind,base_origin,allowed_methods,secret_refs,connector,version FROM connections WHERE tenant_id=:t AND status='active'"), dict(t=cl.tenant_id))).all()
            conns = {r.name: ConnectionInfo(r.name, r.kind, r.base_origin, tuple(r.allowed_methods), r.secret_refs, r.connector, r.version) for r in rows}
            runner = Runner(co, http, browser, conns, heartbeat_s=st.heartbeat_seconds, evidence_days=st.evidence_retention_days, hooks=hooks, connection_gate=gate)
            result = await runner.run(cl, defn)
            log.info("execution_yielded", execution=cl.execution_id, result=result, worker=wid)
        except Exception as e:
            log.error("execution_handler_error", execution=cl.execution_id, error=type(e).__name__, msg=str(e)[:200])
        finally:
            sem.release()

    async def check_loop():
        while not stop.is_set():
            try: await connections.run_pending_checks(engine, http.client)
            except Exception as e: log.error("connection_check_error", error=type(e).__name__)
            try: await recheck.run_pending(engine, http, browser, hosts)
            except Exception as e: log.error("exception_check_error", error=type(e).__name__)
            try: await asyncio.wait_for(stop.wait(), 2)
            except asyncio.TimeoutError: pass

    checker = asyncio.create_task(check_loop())
    last_hb = 0.0
    try:
        while not stop.is_set():
            now = asyncio.get_running_loop().time()
            if now - last_hb > 3:
                await co.worker_heartbeat(wid, {"concurrency": st.worker_concurrency, "running": len(running)}); last_hb = now
            await sem.acquire()
            try: cl = await co.claim(wid)
            except Exception as e:
                sem.release(); log.error("claim_error", error=type(e).__name__); await asyncio.sleep(1); continue
            if cl is None:
                sem.release()
                try: await asyncio.wait_for(stop.wait(), st.poll_seconds)
                except asyncio.TimeoutError: pass
                continue
            t = asyncio.create_task(handle(cl)); running.add(t); t.add_done_callback(running.discard)
    finally:
        for t in list(running): t.cancel()           # leases expire; another worker reconciles before any retry
        checker.cancel()
        await co.worker_stopped(wid)
        await browser.close(); await http.close(); await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
