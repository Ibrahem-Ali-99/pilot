"""PostgreSQL-backed durable coordinator. Every method is one short transaction; no transaction spans I/O.

Ownership model: executions.fencing_token increases on every claim/takeover. Every worker write is conditioned on
(execution_id, lease_owner, fencing_token, lease_expires_at > db now()). A stale worker's writes affect 0 rows and raise
StaleLeaseError. This protects the COORDINATOR database only; external systems need their own fencing/idempotency.
"""
from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from pilot.core.errors import StaleLeaseError
from pilot.execution.states import TERMINAL, ExecState, IntentState, check_intent_transition, check_transition
from pilot.workflows.models import QUEUE_TIMEOUT_S

J = lambda o: json.dumps(o, default=str)
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Claim:
    execution_id: str
    tenant_id: str
    fencing_token: int
    worker_id: str
    workflow_version_id: str
    workflow_id: str
    input: dict
    business_key: str
    state_before: str
    claim_count: int
    cancel_requested: bool


class Coordinator:
    def __init__(self, engine: AsyncEngine, *, lease_seconds: float = 15.0):
        self.engine, self.lease_seconds = engine, lease_seconds

    # ---------------------------------------------------------------- events
    @staticmethod
    async def add_event(c: AsyncConnection, *, tenant_id: str, execution_id: str, event_type: str, step_id: str | None = None, attempt_id: str | None = None,
                        worker_id: str | None = None, from_state: str | None = None, to_state: str | None = None, details: dict | None = None) -> None:
        # per-execution sequence; the row lock on executions (held by caller's UPDATE) or the unique constraint serializes seq allocation
        await c.execute(text("""
          INSERT INTO execution_events (tenant_id, execution_id, seq, workflow_version_id, event_type, step_id, attempt_id, worker_id, from_state, to_state, details)
          SELECT :t, :e, COALESCE((SELECT max(seq) FROM execution_events WHERE execution_id=:e),0)+1, x.workflow_version_id, :et, :s, :a, :w, :fs, :ts, CAST(:d AS jsonb)
          FROM executions x WHERE x.id=:e AND x.tenant_id=:t"""),
            dict(t=tenant_id, e=execution_id, et=event_type, s=step_id, a=attempt_id, w=worker_id, fs=from_state, ts=to_state, d=J(details or {})))

    # ---------------------------------------------------------------- workers
    async def worker_heartbeat(self, worker_id: str, info: dict | None = None) -> None:
        async with self.engine.begin() as c:
            await c.execute(text("""INSERT INTO worker_leases (worker_id,status,info) VALUES (:w,'ACTIVE',CAST(:i AS jsonb))
              ON CONFLICT (worker_id) DO UPDATE SET status='ACTIVE', heartbeat_at=now(), info=EXCLUDED.info"""), dict(w=worker_id, i=J(info or {})))

    async def worker_stopped(self, worker_id: str) -> None:
        async with self.engine.begin() as c:
            await c.execute(text("UPDATE worker_leases SET status='STOPPED', heartbeat_at=now() WHERE worker_id=:w"), dict(w=worker_id))

    # ---------------------------------------------------------------- submission
    async def submit(self, *, tenant_id: str, workflow_version_id: str, workflow_id: str, input: dict, input_fingerprint: str, idempotency_key: str,
                     business_key: str, deadline_s: float, submitted_by: str = "") -> tuple[str, bool]:
        """Returns (execution_id, created). Raises ValueError('IDEMPOTENCY_CONFLICT') if key reused with different input."""
        async with self.engine.begin() as c:
            eid = str(uuid.uuid4())
            r = (await c.execute(text("""INSERT INTO executions (id,tenant_id,workflow_id,workflow_version_id,state,input,input_fingerprint,idempotency_key,business_key,deadline_at,submitted_by)
              VALUES (:id,:t,:w,:v,'PENDING',CAST(:i AS jsonb),:f,:k,:b, now() + make_interval(secs => :dl), :by)
              ON CONFLICT (tenant_id, idempotency_key) DO NOTHING RETURNING id"""),
                dict(id=eid, t=tenant_id, w=workflow_id, v=workflow_version_id, i=J(input), f=input_fingerprint, k=idempotency_key, b=business_key, dl=deadline_s, by=submitted_by))).first()
            if r:
                await self.add_event(c, tenant_id=tenant_id, execution_id=eid, event_type="EXECUTION_SUBMITTED", to_state="PENDING", details={"idempotency_key": idempotency_key})
                return eid, True
            row = (await c.execute(text("SELECT id::text, input_fingerprint, workflow_version_id::text FROM executions WHERE tenant_id=:t AND idempotency_key=:k"), dict(t=tenant_id, k=idempotency_key))).one()
            if row.input_fingerprint != input_fingerprint or row.workflow_version_id != workflow_version_id:
                raise ValueError("IDEMPOTENCY_CONFLICT")
            return row.id, False

    # ---------------------------------------------------------------- claiming
    async def claim(self, worker_id: str) -> Optional[Claim]:
        """Atomically claim one ready execution: PENDING/RETRY_WAIT due, or RUNNING with an expired lease (takeover).
        Skips executions whose business object is held by another execution (serialization per logical object). An execution with a
        cancel request is never run: it is closed here. A candidate that cannot be processed is left alone and the next one is taken,
        so that no single row can stop the queue."""
        async with self.engine.begin() as c:
            skip: list[str] = []
            while True:
                row = (await c.execute(text("""
                  SELECT x.id::text AS id, x.state, x.tenant_id, x.cancel_requested,
                         (SELECT COALESCE((v.definition->>'queue_timeout_s')::float8, CAST(:qt AS float8)) FROM workflow_versions v WHERE v.id=x.workflow_version_id) AS queue_s,
                         x.state = 'PENDING' AND x.claim_count = 0 AS never_run, EXTRACT(EPOCH FROM (now() - x.created_at))::float8 AS age_s
                  FROM executions x
                  WHERE ( (x.state IN ('PENDING','RETRY_WAIT') AND x.next_run_at <= now())
                       OR (x.state = 'RUNNING' AND x.lease_expires_at < now())
                       OR (x.state IN ('RETRY_WAIT','AWAITING_APPROVAL') AND x.cancel_requested)
                       OR (x.state = 'AWAITING_APPROVAL' AND EXISTS (SELECT 1 FROM approvals a WHERE a.execution_id=x.id AND a.status='APPROVED' AND a.expires_at > now())) )
                    AND NOT (x.id = ANY(CAST(:skip AS uuid[])))
                    AND NOT EXISTS (SELECT 1 FROM executions h WHERE h.tenant_id=x.tenant_id AND h.workflow_id=x.workflow_id AND h.business_key=x.business_key
                                    AND h.id<>x.id AND h.state IN ('RUNNING','RETRY_WAIT','AWAITING_APPROVAL','RECONCILIATION_REQUIRED'))
                  ORDER BY x.next_run_at, x.created_at
                  FOR UPDATE SKIP LOCKED LIMIT 1"""), dict(skip=skip, qt=QUEUE_TIMEOUT_S))).first()
                if not row: return None
                skip.append(row.id)
                try:
                    async with c.begin_nested():
                        if row.cancel_requested:
                            await self._close_cancelled(c, row.tenant_id, row.id, row.state)
                            continue
                        if row.never_run and row.age_s > row.queue_s:
                            await self._expire_queued(c, row.tenant_id, row.id, row.age_s, row.queue_s)
                            continue
                        return await self._take(c, worker_id, row.id, row.state)
                except Exception as e:           # includes losing the business object to another claimer between SELECT and UPDATE
                    log.warning("claim skipped execution %s: %s", row.id, type(e).__name__)

    async def _take(self, c: AsyncConnection, worker_id: str, execution_id: str, before: str) -> Claim:
        check_transition(before, ExecState.RUNNING)
        r = (await c.execute(text("""UPDATE executions SET state='RUNNING', lease_owner=:w, fencing_token=fencing_token+1,
            lease_expires_at = now() + make_interval(secs => :ls), claim_count=claim_count+1, updated_at=now(), started_at=COALESCE(started_at, now()),
            deadline_at = CASE WHEN state = 'RUNNING' THEN deadline_at ELSE deadline_at + GREATEST(now() - next_run_at, interval '0') END
          WHERE id=CAST(:id AS uuid) RETURNING id::text, tenant_id, fencing_token, workflow_version_id::text, workflow_id, input, business_key, claim_count, cancel_requested"""),
            dict(w=worker_id, ls=self.lease_seconds, id=execution_id))).one()
        await self.add_event(c, tenant_id=r.tenant_id, execution_id=r.id, event_type="EXECUTION_CLAIMED" if before != "RUNNING" else "LEASE_TAKEOVER",
                             worker_id=worker_id, from_state=before, to_state="RUNNING", details={"fencing_token": r.fencing_token, "previous_state": before})
        if before == "RUNNING":                     # mark attempts of the dead owner abandoned (outcome of any in-flight intent handled by the executor)
            await c.execute(text("UPDATE step_attempts SET state='ABANDONED', finished_at=now() WHERE execution_id=CAST(:e AS uuid) AND state='RUNNING'"), dict(e=r.id))
        return Claim(r.id, r.tenant_id, r.fencing_token, worker_id, r.workflow_version_id, r.workflow_id, r.input, r.business_key, before, r.claim_count, r.cancel_requested)

    async def _expire_queued(self, c: AsyncConnection, tenant_id: str, execution_id: str, age_s: float, limit_s: float) -> None:
        """A request too old to act on. It never ran, so there is nothing to reconcile and it may simply be submitted again."""
        await self._release(c, tenant_id, execution_id, "PENDING", ExecState.FAILED, event="EXECUTION_FAILED", category="QUEUE_EXPIRED",
                            message=f"not started: it waited {age_s:.0f} s in the queue, over the limit of {limit_s:.0f} s; nothing was read or written; "
                                    "it is safe to submit again (with a new idempotency key)")

    async def _close_cancelled(self, c: AsyncConnection, tenant_id: str, execution_id: str, before: str) -> None:
        """A cancel request that no owner will ever honour. Nothing external is called: CANCELLED only when no write can have happened."""
        wrote = (await c.execute(text("SELECT 1 FROM operation_intents WHERE execution_id=CAST(:e AS uuid) AND state IN ('IN_FLIGHT','UNCERTAIN','COMMITTED_VERIFIED') LIMIT 1"),
                                 dict(e=execution_id))).first()
        to = ExecState.RECONCILIATION_REQUIRED if wrote else ExecState.CANCELLED
        await self._release(c, tenant_id, execution_id, before, to, event="RECONCILIATION_REQUIRED" if wrote else "EXECUTION_CANCELLED",
                            category="RECONCILIATION_REQUIRED" if wrote else None,
                            message="cancelled while unattended after a write may have been sent; check the target, then cancel" if wrote else None)

    async def _release(self, c: AsyncConnection, tenant_id: str, execution_id: str, before: str, to: ExecState, *, event: str, category: str | None, message: str | None) -> None:
        check_transition(before, to)
        await c.execute(text("""UPDATE executions SET state=:to, lease_owner=NULL, lease_expires_at=NULL, fencing_token=fencing_token+1, updated_at=now(),
              finished_at = CASE WHEN CAST(:term AS boolean) THEN now() ELSE NULL END, error_category=CAST(:ec AS text), error_message=CAST(:em AS text) WHERE id=CAST(:e AS uuid)"""),
            dict(to=to.value, term=to in TERMINAL, ec=category, em=message, e=execution_id))
        await c.execute(text("UPDATE step_attempts SET state='ABANDONED', finished_at=now() WHERE execution_id=CAST(:e AS uuid) AND state='RUNNING'"), dict(e=execution_id))
        await self.add_event(c, tenant_id=tenant_id, execution_id=execution_id, event_type=event, from_state=before, to_state=to.value,
                             details={"by": "coordinator", **({"error_category": category} if category else {})})

    async def abandon(self, cl: Claim, message: str) -> None:
        """End a claimed execution that cannot be run at all."""
        async with self.engine.begin() as c:
            await self._lock_owner(c, cl)
            unresolved = (await c.execute(text("SELECT 1 FROM operation_intents WHERE execution_id=CAST(:e AS uuid) AND state IN ('IN_FLIGHT','UNCERTAIN') LIMIT 1"),
                                          dict(e=cl.execution_id))).first()
            to = ExecState.RECONCILIATION_REQUIRED if unresolved else ExecState.FAILED
            await self._release(c, cl.tenant_id, cl.execution_id, "RUNNING", to, event="RECONCILIATION_REQUIRED" if unresolved else "EXECUTION_FAILED",
                                category="INTERNAL", message=message[:500])

    # ---------------------------------------------------------------- fenced operations
    _FENCE = "id=:e AND state='RUNNING' AND lease_owner=:w AND fencing_token=:ft AND lease_expires_at > now()"

    async def assert_owner(self, c: AsyncConnection, cl: Claim) -> None:
        r = (await c.execute(text(f"SELECT 1 FROM executions WHERE {self._FENCE}"), dict(e=cl.execution_id, w=cl.worker_id, ft=cl.fencing_token))).first()
        if not r: raise StaleLeaseError(f"worker {cl.worker_id} no longer owns {cl.execution_id}")

    async def heartbeat(self, cl: Claim) -> bool:
        """Extends the lease; returns cancel_requested. Raises StaleLeaseError if ownership is lost."""
        async with self.engine.begin() as c:
            r = (await c.execute(text(f"UPDATE executions SET lease_expires_at = now() + make_interval(secs => :ls), updated_at=now() WHERE {self._FENCE} RETURNING cancel_requested"),
                                 dict(e=cl.execution_id, w=cl.worker_id, ft=cl.fencing_token, ls=self.lease_seconds))).first()
            if not r: raise StaleLeaseError(f"heartbeat rejected for {cl.execution_id}")
            await c.execute(text("UPDATE worker_leases SET heartbeat_at=now() WHERE worker_id=:w"), dict(w=cl.worker_id))
            return r.cancel_requested

    async def with_owner(self, cl: Claim):
        """Context manager yielding a connection inside a transaction in which ownership was verified FOR UPDATE."""
        return _Owned(self, cl)

    async def transition(self, cl: Claim, to: ExecState, *, event_type: str, details: dict | None = None, error_category: str | None = None, error_message: str | None = None,
                         output: dict | None = None, retry_in_s: float | None = None, step_id: str | None = None) -> None:
        async with self.engine.begin() as c:
            r = (await c.execute(text(f"SELECT state FROM executions WHERE {self._FENCE} FOR UPDATE"), dict(e=cl.execution_id, w=cl.worker_id, ft=cl.fencing_token))).first()
            if not r: raise StaleLeaseError(f"transition to {to} rejected for {cl.execution_id}")
            check_transition(r.state, to)
            terminal = to in (ExecState.SUCCEEDED, ExecState.FAILED, ExecState.CANCELLED)
            await c.execute(text("""UPDATE executions SET state=:to, lease_owner=NULL, lease_expires_at=NULL, updated_at=now(),
                  next_run_at = CASE WHEN CAST(:ri AS float8) IS NULL THEN next_run_at ELSE now() + make_interval(secs => CAST(:ri AS float8)) END,
                  finished_at = CASE WHEN CAST(:term AS boolean) THEN now() ELSE finished_at END,
                  error_category=CAST(:ec AS text), error_message=CAST(:em AS text), output=COALESCE(CAST(:o AS jsonb), output) WHERE id=:e"""),
                dict(to=to.value, ri=retry_in_s, term=terminal, ec=error_category, em=(error_message or None) and error_message[:500], o=J(output) if output is not None else None, e=cl.execution_id))
            await self.add_event(c, tenant_id=cl.tenant_id, execution_id=cl.execution_id, event_type=event_type, step_id=step_id, worker_id=cl.worker_id,
                                 from_state=r.state, to_state=to.value, details={**(details or {}), **({"error_category": error_category} if error_category else {})})

    async def resume_after_reconciliation(self, tenant_id: str, execution_id: str, *, operator: str, note: str = "") -> bool:
        """Operator/API action: RECONCILIATION_REQUIRED -> RETRY_WAIT (re-queued; the worker reconciles BEFORE any mutation)."""
        async with self.engine.begin() as c:
            r = (await c.execute(text("SELECT state FROM executions WHERE id=:e AND tenant_id=:t FOR UPDATE"), dict(e=execution_id, t=tenant_id))).first()
            if not r or r.state != "RECONCILIATION_REQUIRED": return False
            await c.execute(text("UPDATE executions SET state='RETRY_WAIT', next_run_at=now(), updated_at=now() WHERE id=:e"), dict(e=execution_id))
            await self.add_event(c, tenant_id=tenant_id, execution_id=execution_id, event_type="RECONCILIATION_RESUMED", from_state=r.state, to_state="RETRY_WAIT", details={"operator": operator, "note": note[:200]})
            return True

    async def cancel(self, tenant_id: str, execution_id: str, *, requested_by: str) -> Optional[str]:
        """Returns resulting state or None if not found. Idle executions cancel immediately; RUNNING gets a flag the owner honors."""
        async with self.engine.begin() as c:
            r = (await c.execute(text("SELECT state FROM executions WHERE id=:e AND tenant_id=:t FOR UPDATE"), dict(e=execution_id, t=tenant_id))).first()
            if not r: return None
            st = ExecState(r.state)
            if st in (ExecState.SUCCEEDED, ExecState.FAILED, ExecState.CANCELLED): return st.value
            if st == ExecState.RUNNING:
                await c.execute(text("UPDATE executions SET cancel_requested=true, updated_at=now() WHERE id=:e"), dict(e=execution_id))
                await self.add_event(c, tenant_id=tenant_id, execution_id=execution_id, event_type="CANCEL_REQUESTED", from_state=st.value, to_state=st.value, details={"by": requested_by})
                return "RUNNING"
            check_transition(st, ExecState.CANCELLED)
            await c.execute(text("UPDATE executions SET state='CANCELLED', cancel_requested=true, finished_at=now(), updated_at=now() WHERE id=:e"), dict(e=execution_id))
            await self.add_event(c, tenant_id=tenant_id, execution_id=execution_id, event_type="EXECUTION_CANCELLED", from_state=st.value, to_state="CANCELLED", details={"by": requested_by})
            return "CANCELLED"

    # ---------------------------------------------------------------- checkpoints / attempts
    async def load_checkpoints(self, cl: Claim) -> dict[str, dict]:
        async with self.engine.connect() as c:
            rows = (await c.execute(text("SELECT step_id, state, output, attempt_count, retry_not_before FROM step_executions WHERE execution_id=:e AND tenant_id=:t"), dict(e=cl.execution_id, t=cl.tenant_id))).all()
        return {r.step_id: dict(state=r.state, output=r.output, attempt_count=r.attempt_count, retry_not_before=r.retry_not_before) for r in rows}

    async def begin_attempt(self, cl: Claim, step_id: str) -> tuple[str, int]:
        async with self.engine.begin() as c:
            await self._lock_owner(c, cl)
            await c.execute(text("""INSERT INTO step_executions (tenant_id,execution_id,step_id,state,attempt_count) VALUES (:t,:e,:s,'RUNNING',0)
                ON CONFLICT (execution_id, step_id) DO NOTHING"""), dict(t=cl.tenant_id, e=cl.execution_id, s=step_id))
            n: int = (await c.execute(text("UPDATE step_executions SET attempt_count=attempt_count+1, state='RUNNING', updated_at=now() WHERE execution_id=:e AND step_id=:s RETURNING attempt_count"), dict(e=cl.execution_id, s=step_id))).scalar_one()
            aid = str(uuid.uuid4())
            await c.execute(text("""INSERT INTO step_attempts (id,tenant_id,execution_id,step_id,attempt_no,fencing_token,worker_id,state) VALUES (:id,:t,:e,:s,:n,:ft,:w,'RUNNING')"""),
                            dict(id=aid, t=cl.tenant_id, e=cl.execution_id, s=step_id, n=n, ft=cl.fencing_token, w=cl.worker_id))
            await self.add_event(c, tenant_id=cl.tenant_id, execution_id=cl.execution_id, event_type="STEP_ATTEMPT_STARTED", step_id=step_id, attempt_id=aid, worker_id=cl.worker_id, details={"attempt_no": n})
            return aid, n

    async def finish_attempt(self, cl: Claim, step_id: str, attempt_id: str, *, state: str, step_state: str, output: dict | None = None, error_category: str | None = None,
                             error_message: str | None = None, retry_in_s: float | None = None) -> None:
        assert state in ("SUCCEEDED", "FAILED", "UNCERTAIN")
        async with self.engine.begin() as c:
            await self._lock_owner(c, cl)
            await c.execute(text("UPDATE step_attempts SET state=:s, error_category=:ec, error_message=:em, finished_at=now() WHERE id=:a"), dict(s=state, ec=error_category, em=(error_message or "")[:500] or None, a=attempt_id))
            await c.execute(text("""UPDATE step_executions SET state=:ss, output=COALESCE(CAST(:o AS jsonb), output), error_category=:ec, updated_at=now(),
                  retry_not_before = CASE WHEN CAST(:ri AS float8) IS NULL THEN NULL ELSE now() + make_interval(secs => CAST(:ri AS float8)) END WHERE execution_id=:e AND step_id=:s2"""),
                dict(ss=step_state, o=J(output) if output is not None else None, ec=error_category, ri=retry_in_s, e=cl.execution_id, s2=step_id))
            await self.add_event(c, tenant_id=cl.tenant_id, execution_id=cl.execution_id, event_type=f"STEP_ATTEMPT_{state}", step_id=step_id, attempt_id=attempt_id, worker_id=cl.worker_id,
                                 details={"step_state": step_state, **({"error_category": error_category} if error_category else {})})

    async def record_step(self, cl: Claim, step_id: str, state: str, output: dict | None, event: str) -> None:
        """Checkpoint a step that has no attempt (SKIPPED / control steps)."""
        async with self.engine.begin() as c:
            await self._lock_owner(c, cl)
            await c.execute(text("""INSERT INTO step_executions (tenant_id,execution_id,step_id,state,output) VALUES (:t,:e,:s,:st,CAST(:o AS jsonb))
              ON CONFLICT (execution_id, step_id) DO UPDATE SET state=EXCLUDED.state, output=EXCLUDED.output, updated_at=now()"""),
                dict(t=cl.tenant_id, e=cl.execution_id, s=step_id, st=state, o=J(output) if output is not None else None))
            await self.add_event(c, tenant_id=cl.tenant_id, execution_id=cl.execution_id, event_type=event, step_id=step_id, worker_id=cl.worker_id, details={"step_state": state})

    async def _lock_owner(self, c: AsyncConnection, cl: Claim) -> None:
        r = (await c.execute(text(f"SELECT 1 FROM executions WHERE {self._FENCE} FOR SHARE"), dict(e=cl.execution_id, w=cl.worker_id, ft=cl.fencing_token))).first()
        if not r: raise StaleLeaseError(f"write rejected: {cl.worker_id} (token {cl.fencing_token}) does not own {cl.execution_id}")

    # ---------------------------------------------------------------- identity claims
    async def claim_identity(self, cl: Claim, identity_key: str, business_key: str) -> str | None:
        """None when this business key holds the identity; otherwise the business key that does. A holder keeps it while its execution is
        unfinished or once it may have written to the target; a holder that wrote nothing gives it up."""
        p = dict(t=cl.tenant_id, w=cl.workflow_id, k=identity_key, b=business_key)
        where = "tenant_id=:t AND workflow_id=:w AND identity_key=:k"
        async with self.engine.begin() as c:
            await self._lock_owner(c, cl)
            await c.execute(text("INSERT INTO identity_claims (tenant_id,workflow_id,identity_key,business_key) VALUES (:t,:w,:k,:b) ON CONFLICT DO NOTHING"), p)
            holder: str = (await c.execute(text(f"SELECT business_key FROM identity_claims WHERE {where} FOR UPDATE"), p)).scalar_one()
            if holder == business_key: return None
            held = (await c.execute(text("""SELECT 1 FROM executions e WHERE e.tenant_id=:t AND e.workflow_id=:w AND e.business_key=:h
                  AND (e.state NOT IN ('SUCCEEDED','FAILED','CANCELLED') OR EXISTS (SELECT 1 FROM operation_intents i WHERE i.tenant_id=e.tenant_id
                       AND i.execution_id=e.id AND i.state IN ('IN_FLIGHT','UNCERTAIN','COMMITTED_VERIFIED'))) LIMIT 1"""), {**p, "h": holder})).first()
            if held: return holder
            await c.execute(text(f"UPDATE identity_claims SET business_key=:b, claimed_at=now() WHERE {where}"), p)
        return None

    # ---------------------------------------------------------------- operation intents
    async def get_intent(self, cl: Claim, step_id: str) -> Optional[dict]:
        async with self.engine.connect() as c:
            r = (await c.execute(text("SELECT id::text, state, input_fingerprint, idempotency_key, verification FROM operation_intents WHERE execution_id=:e AND step_id=:s"), dict(e=cl.execution_id, s=step_id))).first()
        return dict(r._mapping) if r else None

    async def ensure_intent(self, cl: Claim, *, step_id: str, connection: str, mutation: str, fingerprint: str, idempotency_key: str | None, business_key: str) -> dict:
        async with self.engine.begin() as c:
            await self._lock_owner(c, cl)
            await c.execute(text("""INSERT INTO operation_intents (tenant_id,execution_id,step_id,business_key,connection,mutation,input_fingerprint,idempotency_key,state)
              VALUES (:t,:e,:s,:b,:cn,:m,:f,:ik,'PLANNED') ON CONFLICT (execution_id, step_id) DO NOTHING"""),
                dict(t=cl.tenant_id, e=cl.execution_id, s=step_id, b=business_key, cn=connection, m=mutation, f=fingerprint, ik=idempotency_key))
            r = (await c.execute(text("SELECT id::text, state, input_fingerprint, idempotency_key, verification FROM operation_intents WHERE execution_id=:e AND step_id=:s"), dict(e=cl.execution_id, s=step_id))).one()
            return dict(r._mapping)

    async def set_intent_state(self, cl: Claim, intent_id: str, to: IntentState, *, attempt_id: str | None = None, verification: dict | None = None, step_id: str | None = None) -> None:
        async with self.engine.begin() as c:
            await self._lock_owner(c, cl)
            cur = (await c.execute(text("SELECT state FROM operation_intents WHERE id=:i FOR UPDATE"), dict(i=intent_id))).one()
            if cur.state != to.value: check_intent_transition(cur.state, to.value)
            await c.execute(text("""UPDATE operation_intents SET state=:s, updated_at=now(), verification=COALESCE(CAST(:v AS jsonb), verification),
                 attempt_ids = CASE WHEN CAST(:a AS uuid) IS NULL OR CAST(:a AS uuid) = ANY(attempt_ids) THEN attempt_ids ELSE attempt_ids || CAST(:a AS uuid) END WHERE id=:i"""),
                dict(s=to.value, v=J(verification) if verification is not None else None, a=attempt_id, i=intent_id))
            await self.add_event(c, tenant_id=cl.tenant_id, execution_id=cl.execution_id, event_type=f"INTENT_{to.value}", step_id=step_id, attempt_id=attempt_id, worker_id=cl.worker_id,
                                 from_state=cur.state, to_state=to.value)

    async def add_reconciliation(self, cl: Claim, intent_id: str, determination: str, details: dict) -> None:
        async with self.engine.begin() as c:
            await self._lock_owner(c, cl)
            await c.execute(text("""INSERT INTO reconciliation_records (tenant_id,intent_id,execution_id,seq,determination,details)
              VALUES (:t,:i,:e,COALESCE((SELECT max(seq) FROM reconciliation_records WHERE intent_id=:i),0)+1,:d,CAST(:x AS jsonb))"""),
                dict(t=cl.tenant_id, i=intent_id, e=cl.execution_id, d=determination, x=J(details)))
            await self.add_event(c, tenant_id=cl.tenant_id, execution_id=cl.execution_id, event_type="RECONCILIATION_RECORDED", worker_id=cl.worker_id, details={"determination": determination})

    async def keep_documents(self, tenant_id: str, documents: list[tuple[str, str, bytes]]) -> None:
        """(sha256, content type, bytes) of documents that passed the check, for the people who have to read them. Immutable."""
        async with self.engine.begin() as c:
            for sha, content_type, data in documents:
                await c.execute(text("INSERT INTO approval_documents (tenant_id,sha256,content_type,content) VALUES (:t,:h,:k,:b) ON CONFLICT DO NOTHING"),
                                dict(t=tenant_id, h=sha, k=content_type, b=data))

    async def add_evidence(self, cl: Claim, *, step_id: str | None, attempt_id: str | None, kind: str, summary: dict, retention_days: int) -> None:
        async with self.engine.begin() as c:
            await self._lock_owner(c, cl)
            await c.execute(text("""INSERT INTO evidence (tenant_id,execution_id,step_id,attempt_id,kind,summary,expires_at)
              VALUES (:t,:e,:s,:a,:k,CAST(:x AS jsonb), now() + make_interval(days => :d))"""),
                dict(t=cl.tenant_id, e=cl.execution_id, s=step_id, a=attempt_id, k=kind, x=J(summary), d=retention_days))


class _Owned:
    def __init__(self, co: Coordinator, cl: Claim): self.co, self.cl = co, cl
    async def __aenter__(self):
        self._cm = self.co.engine.begin(); c = await self._cm.__aenter__()
        await self.co._lock_owner(c, self.cl); return c
    async def __aexit__(self, *a): return await self._cm.__aexit__(*a)
