"""PILOT control plane (FastAPI). Private by default. Tenant is derived from the credential, never from caller-supplied fields."""
from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager, suppress
from typing import Any, Optional

from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from apps.api.catalog import build_router as build_catalog_router
from apps.api.mappings import build_router
from apps.api.operations import build_router as build_operations_router
from apps.api.oversight import build_router as build_oversight_router
from apps.api.web import mount_web
from apps.api.security import build_router as build_security_router, require
from pilot.approvals import service as approvals
from pilot.auth.service import Principal
from pilot.core.config import Settings
from pilot.db.engine import make_engine
from pilot.exceptions import service as exceptions
from pilot.execution.coordinator import Coordinator
from pilot.observability.summary import waiting_on
from pilot.triggers import service as triggers
from pilot.workflows.conditions import resolve
from pilot.workflows.models import WorkflowDefinition, fingerprint, validate_input
from pilot.workflows.store import get_published, publish_version, register_version
from pilot.workflows.validate import WorkflowInvalid

_state: dict[str, Any] = {}
log = logging.getLogger("pilot.api")


async def _scheduler(every_s: float) -> None:
    while True:
        await asyncio.sleep(every_s)
        for job in (lambda: triggers.tick(_state["engine"], _state["co"]), lambda: approvals.sweep(_state["engine"]), lambda: exceptions.sync(_state["engine"])):
            try: await job()
            except Exception as e: log.warning("scheduler job failed: %s", type(e).__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    st = Settings(); _state["engine"] = make_engine(st.database_url); _state["co"] = Coordinator(_state["engine"], lease_seconds=st.lease_seconds)
    task = asyncio.create_task(_scheduler(float(os.environ.get("PILOT_SCHEDULER_SECONDS", "1")))) if os.environ.get("PILOT_SCHEDULER", "1") == "1" else None
    try: yield
    finally:
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError): await task
        await _state["engine"].dispose()


app = FastAPI(title="PILOT control plane", version="1.4.0-phase5", lifespan=lifespan, description="Local control plane: sessions, expiring service keys and server-side roles. Terminate TLS in front of it before any network exposure.")


app.include_router(build_security_router(lambda: _state["engine"]))
app.include_router(build_router(lambda: _state["engine"]))
app.include_router(build_catalog_router(lambda: _state["engine"]))
app.include_router(build_operations_router(lambda: _state["engine"], lambda: _state["co"]))
app.include_router(build_oversight_router(lambda: _state["engine"], lambda: _state["co"]))
mount_web(app)


class SubmitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workflow_id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,47}$")
    version: Optional[int] = Field(default=None, ge=1)
    input: dict[str, Any]
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9._:\-]+$")


class ExecutionOut(BaseModel):
    id: str; tenant_id: str; workflow_id: str; workflow_version_id: str; state: str; input: dict; business_key: str; output: Optional[dict] = None
    error_category: Optional[str] = None; error_message: Optional[str] = None; claim_count: int; cancel_requested: bool; created_at: str; updated_at: str; finished_at: Optional[str] = None
    waiting_on: Optional[dict] = None      # why a queued execution is not being claimed


COLS = "id::text, tenant_id, workflow_id, workflow_version_id::text, state, input, business_key, output, error_category, error_message, claim_count, cancel_requested, created_at::text, updated_at::text, finished_at::text, " + waiting_on("executions")


@app.get("/health")
async def health(): return {"status": "ok"}


@app.get("/ready")
async def ready():
    try:
        async with _state["engine"].connect() as c: await c.execute(text("SELECT 1"))
        return {"status": "ready"}
    except Exception as e: raise HTTPException(503, "database unavailable") from e


@app.get("/v1/workers")
async def workers(me: Principal = Depends(require("execution.read"))):
    async with _state["engine"].connect() as c:
        rows = (await c.execute(text("SELECT worker_id, status, started_at::text, heartbeat_at::text, (now()-heartbeat_at) < interval '15 seconds' AS alive, info FROM worker_leases ORDER BY started_at DESC LIMIT 50"))).all()
    return [dict(r._mapping) for r in rows]


@app.post("/v1/workflows", status_code=201)
async def register_workflow(defn: WorkflowDefinition, me: Principal = Depends(require("workflow.publish"))):
    try: return await register_version(_state["engine"], me.tenant_id, defn)
    except WorkflowInvalid as e: raise HTTPException(422, detail=[str(i) for i in e.issues]) from e


@app.post("/v1/workflows/{workflow_id}/versions/{version}/publish")
async def publish(workflow_id: str, version: int, me: Principal = Depends(require("workflow.publish"))):
    try: r = await publish_version(_state["engine"], me.tenant_id, workflow_id, version)
    except WorkflowInvalid as e: raise HTTPException(422, detail=[str(i) for i in e.issues]) from e
    if r is None: raise HTTPException(404, "workflow version not found")
    return r


@app.get("/v1/workflows/{workflow_id}/versions")
async def versions(workflow_id: str, me: Principal = Depends(require("workflow.read"))):
    async with _state["engine"].connect() as c:
        rows = (await c.execute(text("SELECT id::text, version, status, content_hash, created_at::text, published_at::text FROM workflow_versions WHERE tenant_id=:t AND workflow_id=:w ORDER BY version"), dict(t=me.tenant_id, w=workflow_id))).all()
    return [dict(r._mapping) for r in rows]


@app.post("/v1/executions", status_code=202)
async def submit(req: SubmitRequest, me: Principal = Depends(require("execution.submit"))):
    wf = await get_published(_state["engine"], me.tenant_id, req.workflow_id, req.version)
    if not wf: raise HTTPException(404, "published workflow version not found")
    defn = WorkflowDefinition.model_validate(wf["definition"])
    errs = validate_input(defn.input_schema, req.input)
    if errs: raise HTTPException(422, detail=errs)
    bk = str(resolve(defn.business_key, {"input": req.input}))
    try:
        eid, created = await _state["co"].submit(tenant_id=me.tenant_id, workflow_version_id=wf["id"], workflow_id=req.workflow_id, input=req.input,
                                                 input_fingerprint=fingerprint({"wv": wf["id"], "input": req.input}), idempotency_key=req.idempotency_key, business_key=bk, deadline_s=defn.execution_timeout_s, submitted_by=me.ref)
    except ValueError as e:
        if str(e) == "IDEMPOTENCY_CONFLICT": raise HTTPException(409, "idempotency key already used with a different input or workflow version") from e
        raise
    return {"id": eid, "created": created}


async def _owned(c, me: Principal, eid: str):
    r = (await c.execute(text(f"SELECT {COLS} FROM executions WHERE id=CAST(:e AS uuid) AND tenant_id=:t"), dict(e=eid, t=me.tenant_id))).first()
    if not r: raise HTTPException(404, "execution not found")
    return r


def _uuid(eid: str) -> str:
    import uuid
    try: return str(uuid.UUID(eid))
    except ValueError: raise HTTPException(404, "execution not found") from None


@app.get("/v1/executions/{eid}", response_model=ExecutionOut)
async def get_execution(eid: str, me: Principal = Depends(require("execution.read"))):
    async with _state["engine"].connect() as c: return dict((await _owned(c, me, _uuid(eid)))._mapping)


@app.get("/v1/executions", response_model=list[ExecutionOut])
async def list_executions(state: Optional[str] = None, limit: int = Query(50, ge=1, le=500), me: Principal = Depends(require("execution.read"))):
    async with _state["engine"].connect() as c:
        rows = (await c.execute(text(f"SELECT {COLS} FROM executions WHERE tenant_id=:t AND (CAST(:s AS text) IS NULL OR state=:s) ORDER BY created_at DESC LIMIT :l"), dict(t=me.tenant_id, s=state, l=limit))).all()
    return [dict(r._mapping) for r in rows]


@app.get("/v1/executions/{eid}/steps")
async def steps(eid: str, me: Principal = Depends(require("execution.read"))):
    eid = _uuid(eid)
    async with _state["engine"].connect() as c:
        await _owned(c, me, eid)
        se = (await c.execute(text("SELECT step_id, state, output, attempt_count, error_category, updated_at::text FROM step_executions WHERE execution_id=CAST(:e AS uuid) AND tenant_id=:t ORDER BY updated_at"), dict(e=eid, t=me.tenant_id))).all()
        at = (await c.execute(text("SELECT id::text, step_id, attempt_no, fencing_token, worker_id, state, error_category, started_at::text, finished_at::text FROM step_attempts WHERE execution_id=CAST(:e AS uuid) AND tenant_id=:t ORDER BY started_at"), dict(e=eid, t=me.tenant_id))).all()
    return {"steps": [dict(r._mapping) for r in se], "attempts": [dict(r._mapping) for r in at]}


@app.get("/v1/executions/{eid}/events")
async def events(eid: str, after_seq: int = 0, me: Principal = Depends(require("execution.read"))):
    eid = _uuid(eid)
    async with _state["engine"].connect() as c:
        await _owned(c, me, eid)
        rows = (await c.execute(text("SELECT seq, event_type, step_id, attempt_id::text, worker_id, from_state, to_state, details, workflow_version_id::text, tenant_id, created_at::text FROM execution_events WHERE execution_id=CAST(:e AS uuid) AND tenant_id=:t AND seq>:a ORDER BY seq"), dict(e=eid, t=me.tenant_id, a=after_seq))).all()
    return [dict(r._mapping) for r in rows]


@app.get("/v1/executions/{eid}/evidence")
async def evidence(eid: str, me: Principal = Depends(require("execution.read"))):
    eid = _uuid(eid)
    async with _state["engine"].connect() as c:
        await _owned(c, me, eid)
        rows = (await c.execute(text("SELECT id::text, step_id, attempt_id::text, kind, summary, sensitivity, created_at::text, expires_at::text FROM evidence WHERE execution_id=CAST(:e AS uuid) AND tenant_id=:t AND sensitivity='sanitized' ORDER BY created_at"), dict(e=eid, t=me.tenant_id))).all()
    return [dict(r._mapping) for r in rows]


@app.post("/v1/executions/{eid}/cancel")
async def cancel(eid: str, me: Principal = Depends(require("execution.cancel"))):
    r = await _state["co"].cancel(me.tenant_id, _uuid(eid), requested_by=me.name)
    if r is None: raise HTTPException(404, "execution not found")
    return {"state": r}


@app.get("/v1/reconciliation")
async def reconciliation(me: Principal = Depends(require("execution.read"))):
    async with _state["engine"].connect() as c:
        ex = (await c.execute(text(f"SELECT {COLS} FROM executions WHERE tenant_id=:t AND state='RECONCILIATION_REQUIRED' ORDER BY updated_at"), dict(t=me.tenant_id))).all()
        out = []
        for e in ex:
            it = (await c.execute(text("SELECT id::text, step_id, state, business_key, verification FROM operation_intents WHERE execution_id=CAST(:e AS uuid) AND tenant_id=:t"), dict(e=e.id, t=me.tenant_id))).all()
            rec = (await c.execute(text("SELECT intent_id::text, seq, determination, details, created_at::text FROM reconciliation_records WHERE execution_id=CAST(:e AS uuid) AND tenant_id=:t ORDER BY created_at"), dict(e=e.id, t=me.tenant_id))).all()
            out.append({"execution": dict(e._mapping), "intents": [dict(i._mapping) for i in it], "records": [dict(r._mapping) for r in rec]})
    return out


@app.post("/v1/executions/{eid}/resume-reconciliation")
async def resume(eid: str, me: Principal = Depends(require("exception.resolve"))):
    ok = await _state["co"].resume_after_reconciliation(me.tenant_id, _uuid(eid), operator=me.name)
    if not ok: raise HTTPException(409, "execution is not awaiting reconciliation")
    return {"state": "RETRY_WAIT"}
