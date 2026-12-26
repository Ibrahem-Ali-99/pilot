"""Durable exceptions derived from persisted execution facts, with a closed set of resolution actions. There is no 'mark successful'."""
from __future__ import annotations

import json
import logging
import uuid
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from pilot.auth.service import Principal, set_actor
from pilot.execution.coordinator import Coordinator
from pilot.workflows.conditions import resolve
from pilot.workflows.models import WorkflowDefinition, fingerprint
from pilot.workflows.store import get_published

OPTIONS = {
    "unknown_external_commit": ["recheck", "resume", "escalate", "cancel"],
    "partial_synchronization": ["recheck", "resume", "escalate", "cancel"],
    "conflicting_external_record": ["recheck", "resume", "reject", "escalate", "cancel"],
    "unsupported_interface": ["recheck", "resume", "escalate", "cancel"],
    "unresolved_mapping": ["resume", "escalate", "cancel"],
    "validation_failure": ["resume", "reject", "escalate", "cancel"],
    "connection_failure": ["recheck", "resume", "escalate", "cancel"],
    "required_approval": ["escalate", "cancel"],
    "revoked_authorization": ["resume", "escalate", "cancel"],
    "other_failure": ["resume", "escalate", "cancel"],
}


class ExceptionError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail); self.status, self.detail = status, detail


def categorize(state: str, error: str | None, committed: list, uncertain: list, has_mapping_request: bool) -> str:
    if state == "AWAITING_APPROVAL": return "required_approval"
    if uncertain or state == "RECONCILIATION_REQUIRED": return "unknown_external_commit"
    if committed: return "partial_synchronization"             # something is applied and the workflow did not finish
    if (error or "").startswith("APPROVAL_") or error in ("POLICY_BLOCKED", "AUTHORIZATION"): return "revoked_authorization"
    if error == "CONFLICT": return "conflicting_external_record"
    if error == "TARGET_NOT_RESOLVED": return "unresolved_mapping" if has_mapping_request else "unsupported_interface"
    if error in ("VALIDATION", "INVALID_BINDING", "REJECTED"): return "validation_failure"
    if error in ("NETWORK", "TRANSIENT", "TIMEOUT", "RATE_LIMITED", "AUTHENTICATION", "BROWSER_CRASH"): return "connection_failure"
    return "other_failure"


async def _facts(c: AsyncConnection, ex) -> dict:
    intents = (await c.execute(text("SELECT step_id, state, connection, business_key FROM operation_intents WHERE execution_id=CAST(:e AS uuid)"), dict(e=ex.id))).all()
    skipped = {r[0] for r in await c.execute(text("SELECT step_id FROM step_executions WHERE execution_id=CAST(:e AS uuid) AND state='SKIPPED'"), dict(e=ex.id))}
    d: dict = (await c.execute(text("SELECT definition FROM workflow_versions WHERE id=CAST(:v AS uuid)"), dict(v=ex.workflow_version_id))).scalar_one()
    brief = lambda i: {"step": i.step_id, "connection": i.connection, "record": i.business_key}
    done = [brief(i) for i in intents if i.state == "COMMITTED_VERIFIED"]
    unsure = [brief(i) for i in intents if i.state in ("IN_FLIGHT", "UNCERTAIN")]
    known = {x["step"] for x in done + unsure}
    pending = [{"step": s["id"], "connection": s.get("connection")} for s in d["steps"] if s.get("mutation") == "mutating" and s["id"] not in known and s["id"] not in skipped]
    failed = (await c.execute(text("SELECT step_id FROM step_executions WHERE execution_id=CAST(:e AS uuid) AND state IN ('FAILED','UNCERTAIN') ORDER BY updated_at DESC LIMIT 1"), dict(e=ex.id))).scalar_one_or_none()
    mapping: bool = (await c.execute(text("SELECT EXISTS(SELECT 1 FROM mapping_requests WHERE execution_id=CAST(:e AS uuid))"), dict(e=ex.id))).scalar_one()
    return {"done": done, "unsure": unsure, "pending": pending, "step": failed, "mapping": mapping}


async def _event(c, tenant: str, exception_id: str, event: str, actor: str, details: dict | None = None) -> None:
    await c.execute(text("INSERT INTO exception_events (tenant_id, exception_id, event, actor, details) VALUES (:t, CAST(:i AS uuid), :e, :a, CAST(:d AS jsonb))"),
                    dict(t=tenant, i=exception_id, e=event, a=actor, d=json.dumps(details or {})))


log = logging.getLogger(__name__)


async def _record(c: AsyncConnection, ex) -> None:
    f = await _facts(c, ex)
    cat = categorize(ex.state, ex.error_category, f["done"], f["unsure"], f["mapping"])
    row = dict(t=ex.tenant_id, e=ex.id, w=ex.workflow_id, s=f["step"], c=cat, b=ex.business_key, d=json.dumps(f["done"]), p=json.dumps(f["pending"]), u=json.dumps(f["unsure"]),
               ev=json.dumps({"state": ex.state, "error_category": ex.error_category}), o=OPTIONS[cat])
    xid: str = (await c.execute(text("""INSERT INTO exceptions (tenant_id, execution_id, workflow_id, step_id, category, business_key, completed, pending, uncertain, evidence, options)
          VALUES (:t, CAST(:e AS uuid), :w, :s, :c, :b, CAST(:d AS jsonb), CAST(:p AS jsonb), CAST(:u AS jsonb), CAST(:ev AS jsonb), :o)
          ON CONFLICT (execution_id) DO UPDATE SET step_id=EXCLUDED.step_id, category=EXCLUDED.category, completed=EXCLUDED.completed, pending=EXCLUDED.pending,
            uncertain=EXCLUDED.uncertain, evidence=EXCLUDED.evidence, options=EXCLUDED.options, updated_at=now()
          RETURNING id::text"""), row)).scalar_one()
    if ex.had != cat: await _event(c, ex.tenant_id, xid, "OPENED" if ex.had is None else "RECLASSIFIED", "system:exceptions", {"from": ex.had, "to": cat})


async def sync(engine: AsyncEngine, limit: int = 100) -> None:
    """Idempotent: record one exception per stuck or failed execution, refresh it, and resolve it only on a later VERIFIED success."""
    async with engine.begin() as c:
        await set_actor(c, "system:exceptions")
        await c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('pilot:exceptions', 0))"))
        stuck = (await c.execute(text("""SELECT e.id::text, e.tenant_id, e.workflow_id, e.workflow_version_id::text, e.business_key, e.state, e.error_category, x.id::text AS xid, x.category AS had
              FROM executions e LEFT JOIN exceptions x ON x.execution_id=e.id
              WHERE e.state IN ('FAILED','RECONCILIATION_REQUIRED','AWAITING_APPROVAL') AND (x.id IS NULL OR (x.status IN ('OPEN','ESCALATED') AND x.updated_at < e.updated_at))
              ORDER BY e.updated_at LIMIT :l"""), dict(l=limit))).all()
        for ex in stuck:
            try:                                   # one failure that cannot be recorded must not stop the others
                async with c.begin_nested():
                    await _record(c, ex)
            except Exception as e:
                log.warning("exception sync skipped execution %s: %s", ex.id, type(e).__name__)
        done = (await c.execute(text("""SELECT x.id::text AS xid, x.tenant_id, s.id::text AS by_id, s.output->>'result' AS result FROM exceptions x
              JOIN executions src ON src.id=x.execution_id
              JOIN LATERAL (SELECT e.id, e.output FROM executions e WHERE e.tenant_id=x.tenant_id AND e.workflow_id=x.workflow_id AND e.business_key=x.business_key AND e.state='SUCCEEDED'
                            AND (e.created_at > src.created_at OR e.id=src.id) AND COALESCE(e.output->>'result','') <> 'no_shipment' ORDER BY e.created_at DESC LIMIT 1) s ON true
              WHERE x.status IN ('OPEN','ESCALATED') LIMIT :l"""), dict(l=limit))).all()
        for r in done:
            await c.execute(text("UPDATE exceptions SET status='RESOLVED', updated_at=now() WHERE id=CAST(:i AS uuid)"), dict(i=r.xid))
            await _event(c, r.tenant_id, r.xid, "RESOLVED_BY_VERIFIED_SUCCESS", "system:exceptions", {"execution_id": r.by_id, "result": r.result})


COLS = """id::text, execution_id::text, workflow_id, step_id, category, business_key, completed, pending, uncertain, evidence, options, status,
  followup_execution_id::text, created_at::text, updated_at::text"""


def _uuid(value: str) -> str:
    try: return str(uuid.UUID(value))
    except ValueError: raise ExceptionError(404, "exception not found") from None


async def list_all(engine: AsyncEngine, tenant: str, status: str | None) -> list[dict]:
    await sync(engine)
    async with engine.connect() as c:
        rows = (await c.execute(text(f"SELECT {COLS} FROM exceptions WHERE tenant_id=:t AND (CAST(:s AS text) IS NULL OR status=:s) ORDER BY created_at DESC LIMIT 200"), dict(t=tenant, s=status))).all()
    return [dict(r._mapping) for r in rows]


async def get(engine: AsyncEngine, tenant: str, exception_id: str) -> dict:
    xid = _uuid(exception_id)
    async with engine.connect() as c:
        r = (await c.execute(text(f"SELECT {COLS} FROM exceptions WHERE id=CAST(:i AS uuid) AND tenant_id=:t"), dict(i=xid, t=tenant))).first()
        if not r: raise ExceptionError(404, "exception not found")
        history = (await c.execute(text("SELECT event, actor, details, created_at::text FROM exception_events WHERE exception_id=CAST(:i AS uuid) ORDER BY id"), dict(i=xid))).all()
        checks = (await c.execute(text("SELECT id::text, status, result, requested_by, created_at::text, finished_at::text FROM exception_checks WHERE exception_id=CAST(:i AS uuid) ORDER BY created_at DESC LIMIT 20"), dict(i=xid))).all()
    return {**dict(r._mapping), "history": [dict(h._mapping) for h in history], "checks": [dict(k._mapping) for k in checks]}


async def act(engine: AsyncEngine, co: Coordinator, me: Principal, exception_id: str, action: str, note: str = "") -> dict:
    x = await get(engine, me.tenant_id, exception_id)
    if x["status"] not in ("OPEN", "ESCALATED"): raise ExceptionError(409, f"exception is {x['status']}")
    if action not in x["options"]: raise ExceptionError(422, f"action {action!r} is not permitted for {x['category']}")
    followup: Optional[str] = None
    status: Optional[str] = None
    async with engine.connect() as c:
        ex = (await c.execute(text("SELECT state, input, workflow_id, deadline_at FROM executions WHERE id=CAST(:e AS uuid)"), dict(e=x["execution_id"]))).one()
    if action == "recheck":
        async with engine.begin() as c:
            await c.execute(text("INSERT INTO exception_checks (tenant_id, exception_id, requested_by) VALUES (:t, CAST(:i AS uuid), :a)"), dict(t=me.tenant_id, i=x["id"], a=me.ref))
    elif action == "resume":
        if ex.state == "RECONCILIATION_REQUIRED":
            if not await co.resume_after_reconciliation(me.tenant_id, x["execution_id"], operator=me.ref, note=note): raise ExceptionError(409, "execution is not awaiting reconciliation")
        elif ex.state == "FAILED":
            followup = await _follow_up(engine, co, me, x, ex)
        else: raise ExceptionError(409, f"nothing to resume while the execution is {ex.state}")
    elif action == "escalate": status = "ESCALATED"
    else:                                                       # cancel remaining work / reject the record: closed as NOT successful
        if ex.state not in ("FAILED", "CANCELLED"): await co.cancel(me.tenant_id, x["execution_id"], requested_by=me.ref)
        status = "CLOSED_UNRESOLVED"
    async with engine.begin() as c:
        await set_actor(c, me.ref)
        await c.execute(text("UPDATE exceptions SET status=COALESCE(CAST(:s AS text), status), followup_execution_id=COALESCE(CAST(:f AS uuid), followup_execution_id), updated_at=now() WHERE id=CAST(:i AS uuid)"),
                        dict(s=status, f=followup, i=x["id"]))
        await _event(c, me.tenant_id, x["id"], action.upper(), me.ref, {"note": note[:300], **({"followup_execution_id": followup} if followup else {})})
    return {"id": x["id"], "action": action, "followup_execution_id": followup, "status": status or x["status"]}


async def _follow_up(engine: AsyncEngine, co: Coordinator, me: Principal, x: dict, ex) -> str:
    """A NEW execution of the same input. It reads live state first, so verified operations are found and not repeated; approvals apply afresh."""
    if x["followup_execution_id"]:
        async with engine.connect() as c:
            prev: str = (await c.execute(text("SELECT state FROM executions WHERE id=CAST(:e AS uuid)"), dict(e=x["followup_execution_id"]))).scalar_one()
        if prev not in ("FAILED", "CANCELLED"): raise ExceptionError(409, f"a follow-up execution is already {prev}")
    wf = await get_published(engine, me.tenant_id, ex.workflow_id, None)
    if not wf: raise ExceptionError(409, "no published workflow version")
    defn = WorkflowDefinition.model_validate(wf["definition"])
    attempt = sum(1 for h in x["history"] if h["event"] == "RESUME") + 1
    eid, _ = await co.submit(tenant_id=me.tenant_id, workflow_version_id=wf["id"], workflow_id=ex.workflow_id, input=ex.input,
                             input_fingerprint=fingerprint({"wv": wf["id"], "input": ex.input}), idempotency_key=f"exc:{x['id']}:{attempt}",
                             business_key=str(resolve(defn.business_key, {"input": ex.input})), deadline_s=defn.execution_timeout_s, submitted_by=me.ref)
    return eid
