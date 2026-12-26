"""Read-only 'recheck external state', performed by the worker. Runs only the reconciliation READ steps; it has no path to a mutation."""
from __future__ import annotations

import asyncio
import json

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from pilot.connectors import connections
from pilot.connectors.registry import get, step_errors
from pilot.core.errors import PilotError
from pilot.evidence.sanitize import carry
from pilot.integrations.browser import BrowserRuntime, run_session
from pilot.integrations.http import HttpExecutor
from pilot.workflows.conditions import evaluate
from pilot.workflows.models import ApiRequestStep, BrowserSessionStep, WorkflowDefinition


async def run_pending(engine: AsyncEngine, http: HttpExecutor, browser: BrowserRuntime, hosts: set[str], limit: int = 5) -> int:
    async with engine.connect() as c:
        rows = (await c.execute(text("""SELECT k.id::text, k.tenant_id, x.execution_id::text, e.input, v.definition FROM exception_checks k
              JOIN exceptions x ON x.id=k.exception_id JOIN executions e ON e.id=x.execution_id JOIN workflow_versions v ON v.id=e.workflow_version_id
              WHERE k.status='PENDING' ORDER BY k.created_at LIMIT :l"""), dict(l=limit))).all()
    for r in rows:
        status = "DONE"
        try: result = await _check(engine, http, browser, hosts, r)
        except Exception as e:
            status, result = "FAILED", {"error": type(e).__name__}
        async with engine.begin() as c:
            await c.execute(text("UPDATE exception_checks SET status=:s, result=CAST(:r AS jsonb), finished_at=now() WHERE id=CAST(:i AS uuid) AND status='PENDING'"),
                            dict(s=status, r=json.dumps(result), i=r.id))
    return len(rows)


async def _check(engine, http, browser, hosts, r) -> dict:
    defn = WorkflowDefinition.model_validate(r.definition)
    async with engine.connect() as c:
        cps = (await c.execute(text("SELECT step_id, output FROM step_executions WHERE execution_id=CAST(:e AS uuid) AND state IN ('SUCCEEDED','SKIPPED')"), dict(e=r.execution_id))).all()
        attempted = {x[0] for x in await c.execute(text("SELECT step_id FROM operation_intents WHERE execution_id=CAST(:e AS uuid)"), dict(e=r.execution_id))}
    ctx = {"input": r.input, "steps": {x.step_id: {"output": x.output or {}} for x in cps}}
    out: dict[str, str] = {}
    for step in defn.steps:
        if step.reconcile is None or step.id not in attempted: continue
        read = next(s for s in defn.steps if s.id == step.reconcile.read_step)
        assert isinstance(read, (ApiRequestStep, BrowserSessionStep))
        try:
            conn = await connections.info(engine, r.tenant_id, read.connection)
            if problems := step_errors(get(conn.connector), read): raise PermissionError(str(problems))
            timeout = read.timeout.step_timeout_s
            call = http.execute(conn, read, ctx, timeout) if isinstance(read, ApiRequestStep) else run_session(browser, conn, read, ctx, hosts)
            seen = carry(await asyncio.wait_for(call, timeout + 5))
        except (PilotError, asyncio.TimeoutError, PermissionError):
            out[step.id] = "UNREADABLE"; continue
        rctx = {"input": r.input, "steps": {**ctx["steps"], read.id: {"output": seen}}}
        out[step.id] = "APPLIED" if evaluate(step.reconcile.committed_when, rctx) else "NOT_APPLIED" if evaluate(step.reconcile.absent_when, rctx) else "DIFFERENT"
    return {"operations": out}
