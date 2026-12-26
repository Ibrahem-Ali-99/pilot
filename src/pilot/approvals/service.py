"""Durable approvals: policy evaluation, request + pause (executor), decision (humans, via the API), single consumption (executor)."""
from __future__ import annotations

import json
import logging
import hashlib
import uuid
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from pilot.approvals.binding import digest
from pilot.auth.service import Principal, audit, set_actor
from pilot.core.errors import ErrorCategory as EC, PilotError, StaleLeaseError
from pilot.evidence.sanitize import faithful
from pilot.execution.coordinator import Claim, Coordinator
from pilot.workflows.conditions import evaluate, resolve
from pilot.workflows.models import ApiRequestStep, BrowserSessionStep, Condition, OpClick, OpFill, OpSelect

log = logging.getLogger(__name__)
DEFAULT_TTL_S, MAX_TTL_S = 3600, 86400
MAPPED_POLICY = {"id": "builtin:mapped", "version": 1, "name": "mapped-field review", "requires_distinct": True, "ttl_s": 900, "risk": "high", "bind": []}


class ApprovalError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail); self.status, self.detail = status, detail


class ApprovalNeeded(PilotError):
    """Raised before a committing action when an operator-mapped submission has no matching approval. Nothing was sent."""
    def __init__(self, mappings: list[dict]):
        super().__init__(EC.APPROVAL_REQUIRED, "operator-mapped submission needs review", mutation_possible=False)
        self.mappings = mappings


# ------------------------------------------------------------------------------------------------ policy and binding
async def required_policy(engine: AsyncEngine, tenant: str, workflow_id: str, step_id: str, ctx: dict) -> Optional[dict]:
    from pydantic import TypeAdapter
    async with engine.connect() as c:
        rows = (await c.execute(text("SELECT id::text, name, version, rule FROM approval_policies WHERE tenant_id=:t AND workflow_id=:w AND step_id=:s AND enabled ORDER BY name"),
                                dict(t=tenant, w=workflow_id, s=step_id))).all()
    matched = []
    for r in rows:
        if r.rule.get("when") is not None:
            try: needed = evaluate(TypeAdapter(Condition).validate_python(r.rule["when"]), ctx)
            except Exception: needed = True                       # a policy that cannot be evaluated requires approval
            if not needed: continue
        matched.append(r)
    if not matched: return None
    return {"id": matched[0].id, "version": matched[0].version, "name": matched[0].name,
            "requires_distinct": any(r.rule.get("requires_distinct", False) for r in matched),            # the strictest of all matching policies
            "ttl_s": min(int(r.rule.get("ttl_s", DEFAULT_TTL_S)) for r in matched),
            "risk": "high" if any(r.rule.get("risk") == "high" for r in matched) else "standard",
            "bind": sorted({b for r in matched for b in r.rule.get("bind", [])}),
            "also": [{"id": r.id, "version": r.version} for r in matched[1:]]}


def identity(policy: dict) -> list:
    return [(policy["id"], policy["version"])] + [(p["id"], p["version"]) for p in policy.get("also", [])]


def data_refs(step, bind: list[str]) -> list[str]:
    """References that say WHAT the operation does (not whether or how it runs: branch decisions stay committed)."""
    from pilot.workflows.conditions import refs_in
    if isinstance(step, ApiRequestStep): found = refs_in([step.path_params, step.query, step.json_body])
    else: found = refs_in([a.value for a in step.actions if isinstance(a, (OpFill, OpSelect))])
    return sorted(set(found) | set(bind) | set(step.approval_bind))


def _walk(ctx: dict, ref: str) -> Any:
    cur: Any = ctx
    for p in ref.split("."): cur = cur.get(p) if isinstance(cur, dict) else None
    return cur


def describe(step, ctx: dict, bind: list[str]) -> tuple[str, dict]:
    bound = {r: _walk(ctx, r) for r in data_refs(step, bind)}
    if isinstance(step, ApiRequestStep):
        return f"api.request {step.method} {step.path}", {"path_params": {k: resolve(v, ctx) for k, v in step.path_params.items()},
                                                          "body": {k: resolve(v, ctx) for k, v in step.json_body.items()}, "bound": bound}
    assert isinstance(step, BrowserSessionStep)
    clicks = [a for a in step.actions if isinstance(a, OpClick) and a.commits]
    op = " + ".join(f"browser.submit '{a.target.name}' -> POST {a.commit_path}" for a in clicks) or "browser.session"
    return op, {"fields": {a.target.name: str(resolve(a.value, ctx)) for a in step.actions if isinstance(a, (OpFill, OpSelect))}, "bound": bound}


def reviewable(payload: dict) -> dict:
    out = faithful(payload)       # what an approver is shown; the digest always covers the full values
    return out if out == payload else {**out, "display_shortened": True}


def request_digest(cl: Claim, step, conn, business_key: str, operation: str, payload: dict, mappings: list, policy: dict) -> str:
    return digest(tenant=cl.tenant_id, workflow_version=cl.workflow_version_id, execution=cl.execution_id, step=step.id, operation=operation, connector=conn.connector,
                  connection=conn.name, connection_version=conn.version, business_key=business_key, payload=payload, mappings=mappings,
                  policy={"id": policy["id"], "version": policy["version"], "also": policy.get("also", [])})


# ------------------------------------------------------------------------------------------------ executor side
async def live_approval(engine: AsyncEngine, cl: Claim, step_id: str) -> Optional[dict]:
    async with engine.connect() as c:
        r = (await c.execute(text("""SELECT id::text, status, digest, mappings, policy, expires_at > now() AS fresh FROM approvals
              WHERE execution_id=CAST(:e AS uuid) AND step_id=:s AND status IN ('PENDING','APPROVED')"""), dict(e=cl.execution_id, s=step_id))).first()
    return dict(r._mapping) if r else None


async def supersede(co: Coordinator, cl: Claim, approval_id: str, reason: str) -> None:
    async with co.engine.begin() as c:
        await co._lock_owner(c, cl)
        await c.execute(text("UPDATE approvals SET status='SUPERSEDED' WHERE id=CAST(:i AS uuid) AND status IN ('PENDING','APPROVED')"), dict(i=approval_id))
        await co.add_event(c, tenant_id=cl.tenant_id, execution_id=cl.execution_id, event_type="APPROVAL_SUPERSEDED", worker_id=cl.worker_id, details={"approval_id": approval_id, "reason": reason[:120]})


async def request_and_pause(co: Coordinator, cl: Claim, *, step, intent_id: str, conn, business_key: str, operation: str, payload: dict, mappings: list, policy: dict) -> str:
    """One transaction: supersede any live request, record the new one and release the lease in AWAITING_APPROVAL."""
    aid = str(uuid.uuid4())
    d = request_digest(cl, step, conn, business_key, operation, payload, mappings, policy)
    ttl = max(1, min(MAX_TTL_S, int(policy["ttl_s"])))
    async with co.engine.begin() as c:
        r = (await c.execute(text(f"SELECT submitted_by FROM executions WHERE {co._FENCE} FOR UPDATE"), dict(e=cl.execution_id, w=cl.worker_id, ft=cl.fencing_token))).first()
        if not r: raise StaleLeaseError(f"approval request rejected for {cl.execution_id}")
        await set_actor(c, f"worker:{cl.worker_id}")
        await c.execute(text("UPDATE approvals SET status='SUPERSEDED' WHERE execution_id=CAST(:e AS uuid) AND step_id=:s AND status IN ('PENDING','APPROVED')"), dict(e=cl.execution_id, s=step.id))
        await c.execute(text("""INSERT INTO approvals (id, tenant_id, execution_id, workflow_id, workflow_version_id, step_id, intent_id, connection, connector, connection_version,
                business_key, operation, payload, mappings, risk, policy, requires_distinct, initiator, digest, expires_at)
              VALUES (CAST(:id AS uuid), :t, CAST(:e AS uuid), :w, CAST(:v AS uuid), :s, CAST(:i AS uuid), :cn, :ct, :cv, :bk, :op, CAST(:p AS jsonb), CAST(:m AS jsonb), :risk,
                CAST(:pol AS jsonb), :rd, :init, :d, now() + make_interval(secs => :ttl))"""),
            dict(id=aid, t=cl.tenant_id, e=cl.execution_id, w=cl.workflow_id, v=cl.workflow_version_id, s=step.id, i=intent_id, cn=conn.name, ct=conn.connector, cv=conn.version,
                 bk=business_key, op=operation[:300], p=json.dumps(reviewable(payload), default=str), m=json.dumps(faithful(mappings), default=str), risk=policy["risk"],
                 pol=json.dumps(policy), rd=policy["requires_distinct"], init=r.submitted_by, d=d, ttl=ttl))
        await c.execute(text("UPDATE executions SET state='AWAITING_APPROVAL', lease_owner=NULL, lease_expires_at=NULL, updated_at=now() WHERE id=CAST(:e AS uuid)"), dict(e=cl.execution_id))
        await co.add_event(c, tenant_id=cl.tenant_id, execution_id=cl.execution_id, event_type="APPROVAL_REQUESTED", step_id=step.id, worker_id=cl.worker_id,
                           from_state="RUNNING", to_state="AWAITING_APPROVAL", details={"approval_id": aid, "policy": policy["name"]})
    return aid


async def consume(co: Coordinator, cl: Claim, approval_id: str, expected_digest: str) -> None:
    """Single use, checked and marked atomically, immediately before the consequential action."""
    async with co.engine.begin() as c:
        await co._lock_owner(c, cl)
        await set_actor(c, f"worker:{cl.worker_id}")
        r = (await c.execute(text("""UPDATE approvals a SET status='CONSUMED', consumed_at=now()
              WHERE a.id=CAST(:i AS uuid) AND a.execution_id=CAST(:e AS uuid) AND a.tenant_id=:t AND a.status='APPROVED' AND a.expires_at > now() AND a.digest=:d
                AND EXISTS (SELECT 1 FROM users u WHERE u.id=a.decided_by AND u.tenant_id=a.tenant_id AND u.disabled_at IS NULL AND 'approver' = ANY(u.roles))
                AND (NOT a.requires_distinct OR 'user:' || a.decided_by::text <> a.initiator)
                AND (a.policy->>'id' LIKE 'builtin:%' OR EXISTS (SELECT 1 FROM approval_policies p WHERE p.id::text = a.policy->>'id' AND p.enabled AND p.version = (a.policy->>'version')::int))
              RETURNING a.id"""), dict(i=approval_id, e=cl.execution_id, t=cl.tenant_id, d=expected_digest))).first()
        if not r: raise PilotError(EC.APPROVAL_INVALID, "approval is no longer valid for this operation", mutation_possible=False)
        await co.add_event(c, tenant_id=cl.tenant_id, execution_id=cl.execution_id, event_type="APPROVAL_CONSUMED", worker_id=cl.worker_id, details={"approval_id": approval_id})


# ------------------------------------------------------------------------------------------------ human side (API role)
async def _event(c: AsyncConnection, tenant: str, execution_id: str, event: str, details: dict, from_state: str | None = None, to_state: str | None = None) -> None:
    await Coordinator.add_event(c, tenant_id=tenant, execution_id=execution_id, event_type=event, from_state=from_state, to_state=to_state, details=details)


async def _locked(c: AsyncConnection, tenant: str, approval_id: str):
    try: aid = str(uuid.UUID(approval_id))
    except ValueError: raise ApprovalError(404, "approval not found") from None
    head = (await c.execute(text("SELECT execution_id::text FROM approvals WHERE id=CAST(:i AS uuid) AND tenant_id=:t"), dict(i=aid, t=tenant))).first()
    if not head: raise ApprovalError(404, "approval not found")
    ex = (await c.execute(text("SELECT state, cancel_requested FROM executions WHERE id=CAST(:e AS uuid) FOR UPDATE"), dict(e=head.execution_id))).one()     # same order everywhere: execution, then approval
    a = (await c.execute(text("""SELECT id::text, execution_id::text, status, initiator, requires_distinct, created_at, expires_at > now() AS fresh FROM approvals
          WHERE id=CAST(:i AS uuid) FOR UPDATE"""), dict(i=aid))).one()
    return a, ex


async def _fail_execution(c: AsyncConnection, tenant: str, execution_id: str, category: str, message: str) -> None:
    r = (await c.execute(text("""UPDATE executions SET state='FAILED', error_category=:ec, error_message=:m, finished_at=now(), updated_at=now()
          WHERE id=CAST(:e AS uuid) AND tenant_id=:t AND state='AWAITING_APPROVAL' RETURNING id"""), dict(ec=category, m=message, e=execution_id, t=tenant))).first()
    if r: await _event(c, tenant, execution_id, "EXECUTION_FAILED", {"error_category": category}, "AWAITING_APPROVAL", "FAILED")


async def decide(engine: AsyncEngine, me: Principal, approval_id: str, *, approve: bool, reason: str) -> str:
    async with engine.begin() as c:
        a, ex = await _locked(c, me.tenant_id, approval_id)
        problem = None
        if me.kind != "user" or not me.can("approval.decide"): problem = (403, "only an authorised human approver may decide")
        elif a.status != "PENDING": problem = (409, f"approval is {a.status}")
        elif not a.fresh: problem = (409, "approval has expired")
        elif ex.state != "AWAITING_APPROVAL" or ex.cancel_requested: problem = (409, "the execution is no longer waiting for this approval")
        elif a.requires_distinct and a.initiator == me.ref: problem = (403, "the initiator may not decide this approval")
        if problem:
            await audit(c, me.tenant_id, me.ref, "approval.decision_refused", "approvals", a.id, {"why": problem[1]})
        else:
            status = "APPROVED" if approve else "REJECTED"
            await set_actor(c, me.ref)
            await c.execute(text("UPDATE approvals SET status=:s, decided_by=CAST(:u AS uuid), decided_by_name=:n, decided_at=now(), reason=:r WHERE id=CAST(:i AS uuid)"),
                            dict(s=status, u=me.id, n=me.display_name or me.name, r=reason[:300], i=a.id))
            await _event(c, me.tenant_id, a.execution_id, f"APPROVAL_{status}", {"approval_id": a.id, "by": me.ref})
            if approve:                                   # time spent waiting for a person does not count against the execution deadline
                await c.execute(text("UPDATE executions SET next_run_at=now(), deadline_at = deadline_at + (now() - :since), updated_at=now() WHERE id=CAST(:e AS uuid)"), dict(since=a.created_at, e=a.execution_id))
            else:
                await _fail_execution(c, me.tenant_id, a.execution_id, "APPROVAL_REJECTED", "the approver rejected the operation")
    if problem: raise ApprovalError(*problem)          # raised after commit so the refusal is recorded
    return status


async def revoke(engine: AsyncEngine, me: Principal, approval_id: str, reason: str) -> str:
    async with engine.begin() as c:
        a, _ = await _locked(c, me.tenant_id, approval_id)
        if me.kind != "user" or not me.can("approval.decide"): raise ApprovalError(403, "only an authorised human approver may revoke")
        if a.status not in ("PENDING", "APPROVED"): raise ApprovalError(409, f"approval is {a.status}")
        await set_actor(c, me.ref)
        await c.execute(text("UPDATE approvals SET status='REVOKED', reason=:r WHERE id=CAST(:i AS uuid)"), dict(r=reason[:300], i=a.id))
        await _event(c, me.tenant_id, a.execution_id, "APPROVAL_REVOKED", {"approval_id": a.id, "by": me.ref})
        await _fail_execution(c, me.tenant_id, a.execution_id, "APPROVAL_REVOKED", "the approval was revoked")
    return "REVOKED"


async def sweep(engine: AsyncEngine) -> int:
    """Expire overdue approvals and retire those of executions that ended. Run by the API scheduler loop."""
    async with engine.begin() as c:
        due = (await c.execute(text("""SELECT a.id::text, a.tenant_id, a.execution_id::text, a.expires_at <= now() AS overdue, e.state FROM approvals a JOIN executions e ON e.id=a.execution_id
              WHERE a.status IN ('PENDING','APPROVED') AND (a.expires_at <= now() OR e.state IN ('SUCCEEDED','FAILED','CANCELLED'))
              ORDER BY a.created_at LIMIT 100 FOR UPDATE OF e SKIP LOCKED"""))).all()
        await set_actor(c, "system:sweeper")
        for r in due:
            status = "EXPIRED" if r.overdue else "SUPERSEDED"
            try:                                   # one row that cannot be processed must not undo or block the others
                async with c.begin_nested():
                    done = (await c.execute(text("UPDATE approvals SET status=:s WHERE id=CAST(:i AS uuid) AND status IN ('PENDING','APPROVED') RETURNING id"), dict(s=status, i=r.id))).first()
                    if done and r.overdue and r.state == "AWAITING_APPROVAL":
                        await _fail_execution(c, r.tenant_id, r.execution_id, "APPROVAL_EXPIRED", "no valid decision was made in time")
            except Exception as e:
                log.warning("sweep skipped approval %s: %s", r.id, type(e).__name__)
    return len(due)


WORKFLOW_VERSION = "(SELECT w.version FROM workflow_versions w WHERE w.id=approvals.workflow_version_id AND w.tenant_id=approvals.tenant_id) AS workflow_version"
COLS = f"""id::text, execution_id::text, workflow_id, {WORKFLOW_VERSION}, step_id, connection,connector, connection_version, business_key, operation, payload, mappings, risk, policy->>'name' AS policy,
  requires_distinct, initiator, status, digest, created_at::text, expires_at::text, decided_by_name, decided_at::text, reason, consumed_at::text"""


async def list_all(engine: AsyncEngine, tenant: str, status: str | None) -> list[dict]:
    async with engine.connect() as c:
        rows = (await c.execute(text(f"SELECT {COLS} FROM approvals WHERE tenant_id=:t AND (CAST(:s AS text) IS NULL OR status=:s) ORDER BY created_at DESC LIMIT 200"), dict(t=tenant, s=status))).all()
    return [dict(r._mapping) for r in rows]


async def document(engine: AsyncEngine, tenant: str, approval_id: str, sha256: str) -> bytes:
    """The bytes of one document that this approval is bound to. Anything the request does not list is not found."""
    approval = await get(engine, tenant, approval_id)
    listed = {d.get("sha256") for v in (approval["payload"].get("bound") or {}).values() if isinstance(v, list) for d in v if isinstance(d, dict)}
    if sha256 in listed:
        async with engine.connect() as c:
            r = (await c.execute(text("SELECT content FROM approval_documents WHERE tenant_id=:t AND sha256=:h"), dict(t=tenant, h=sha256))).first()
        if r and hashlib.sha256(r.content).hexdigest() == sha256: return bytes(r.content)     # what was approved, or nothing
    raise ApprovalError(404, "document not found")


async def get(engine: AsyncEngine, tenant: str, approval_id: str) -> dict:
    try: aid = str(uuid.UUID(approval_id))
    except ValueError: raise ApprovalError(404, "approval not found") from None
    async with engine.connect() as c:
        r = (await c.execute(text(f"SELECT {COLS} FROM approvals WHERE id=CAST(:i AS uuid) AND tenant_id=:t"), dict(i=aid, t=tenant))).first()
    if not r: raise ApprovalError(404, "approval not found")
    return dict(r._mapping)
