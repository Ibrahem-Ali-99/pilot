"""Durable workflow runner. Executes one claimed execution until it blocks, finishes, or loses ownership.

Safety rules enforced here:
 * Every state write is fenced by lease ownership (Coordinator).
 * A mutating step records an operation intent BEFORE any external mutation (IN_FLIGHT) and is never blindly retried:
   after any possibly-committed failure the runner reads the external state (reconcile) first.
 * SUCCEEDED requires every mutating step's verification step to have passed.
"""
from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable
import random
from typing import Any

from pilot import documents
from pilot.approvals import service as approvals
from pilot.approvals.service import ApprovalNeeded
from pilot.core.errors import ErrorCategory as EC, PilotError, ReconciliationRequired, StaleLeaseError, StopRequested
from pilot.evidence.sanitize import carry, faithful, sanitize
from pilot.execution.coordinator import Claim, Coordinator
from pilot.execution.states import ExecState, IntentState
from pilot.integrations.browser import BrowserRuntime, run_session
from pilot.mappings import registry
from pilot.resolution.policy import RecoveryContext, RecoveryPolicy
from pilot.integrations.http import ConnectionInfo, HttpExecutor
from pilot.workflows.rules import identity_key
from pilot.workflows.conditions import BindingError, evaluate, resolve
from pilot.workflows.transforms import TransformError, apply as apply_transform
from pilot.workflows.models import (ApiRequestStep, BranchStep, BrowserSessionStep, ClaimIdentityStep, DataTransformStep, DocumentCheckStep, OpUploadDocuments, RequireReconciliationStep, StopStep, ValidateStep, VerifyStep, WorkflowDefinition, fingerprint)
from pilot.workflows.validate import topo_order

log = logging.getLogger("pilot.runner")


class Yield(Exception):
    """Execution leaves RUNNING in a controlled way (retry wait / reconciliation / cancel / terminal)."""


class Runner:
    def __init__(self, co: Coordinator, http: HttpExecutor, browser: BrowserRuntime, connections: dict[str, ConnectionInfo], *, heartbeat_s: float, evidence_days: int,
                 hooks: dict | None = None, connection_gate: Callable[[Claim, Any], Awaitable[ConnectionInfo]] | None = None):
        self.connection_gate = connection_gate
        self.co, self.http, self.browser, self.connections = co, http, browser, connections
        self.heartbeat_s, self.evidence_days = heartbeat_s, evidence_days
        from urllib.parse import urlsplit
        self.hosts = {h for c in connections.values() if c.kind == "browser" and (h := urlsplit(c.base_origin).hostname)}
        self.hooks = hooks or {}          # test/benchmark crash hooks: name -> async callable (e.g. kill process)
        self.mappings_enabled = os.environ.get("PILOT_MAPPINGS", "0") == "1"    # Phase 2C: operator-approved mappings and mapping requests
        self.recovery_policy = RecoveryPolicy.from_env()        # Phase 2: 'off' by default => exact Phase 1 behaviour, zero model calls
        self.proposer: Any = None; self.rcache: Any = None
        self.lost: asyncio.Event | None = None; self._cl: Claim | None = None
        if self.recovery_policy.mode == "hybrid":                  # hybrid recovery only through the authenticated inference gateway; never a direct provider URL
            import os as _os
            from pilot.resolution.llm import GatewayProposer
            if _os.environ.get("PILOT_INFERENCE_URL") and _os.environ.get("PILOT_INFERENCE_TOKEN"): self.proposer = GatewayProposer(url=_os.environ["PILOT_INFERENCE_URL"], token=_os.environ["PILOT_INFERENCE_TOKEN"])

    # ------------------------------------------------------------------------------------------------ top level
    MAX_CLAIMS = 10

    async def run(self, cl: Claim, defn: WorkflowDefinition) -> str:
        """Wraps _run_guarded: any unexpected error ends the execution explicitly (never a silent re-claim loop)."""
        try:
            if cl.claim_count > self.MAX_CLAIMS:
                raise RuntimeError(f"execution re-claimed {cl.claim_count} times (poison or crash loop)")
            return await self._run_guarded(cl, defn)
        except StaleLeaseError:
            return "LOST_LEASE"
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.error("unexpected runner error: %s", type(e).__name__)
            try:
                open_ops = len([i for i in (await self._intents(cl)).values() if i["state"] in ("IN_FLIGHT", "UNCERTAIN")])
                if open_ops:
                    await self.co.transition(cl, ExecState.RECONCILIATION_REQUIRED, event_type="RECONCILIATION_REQUIRED", error_category="INTERNAL", error_message=f"{type(e).__name__} with unresolved external operation", details={"open_ops": open_ops})
                    return "RECONCILIATION_REQUIRED"
                await self.co.transition(cl, ExecState.FAILED, event_type="EXECUTION_FAILED", error_category="INTERNAL", error_message=f"{type(e).__name__}: {str(e)[:150]}")
                return "FAILED"
            except StaleLeaseError:
                return "LOST_LEASE"

    async def _run_guarded(self, cl: Claim, defn: WorkflowDefinition) -> str:
        lost = asyncio.Event(); cancel_flag = {"v": cl.cancel_requested}; self.lost, self._cl = lost, cl
        hb = asyncio.create_task(self._heartbeats(cl, lost, cancel_flag))
        work = asyncio.create_task(self._run(cl, defn, cancel_flag))
        lease_lost = asyncio.create_task(lost.wait())
        try:
            done, _ = await asyncio.wait({work, lease_lost}, return_when=asyncio.FIRST_COMPLETED)
            if lost.is_set() and not work.done():
                work.cancel()
                try: await work
                except BaseException: pass
                return "LOST_LEASE"
            return work.result()
        except StaleLeaseError:
            return "LOST_LEASE"
        finally:
            hb.cancel(); lease_lost.cancel()
            for t in (hb, lease_lost):
                try: await t
                except BaseException: pass

    async def _heartbeats(self, cl: Claim, lost: asyncio.Event, flag: dict):
        while True:
            await asyncio.sleep(self.heartbeat_s)
            try: flag["v"] = flag["v"] or await self.co.heartbeat(cl)
            except StaleLeaseError: lost.set(); return
            except Exception as e:
                log.warning("heartbeat error: %s", type(e).__name__)

    # ------------------------------------------------------------------------------------------------ main loop
    async def _run(self, cl: Claim, defn: WorkflowDefinition, cancel: dict) -> str:
        order, _ = topo_order(defn)
        by_id = {s.id: s for s in defn.steps}
        on_demand = {s.reconcile.read_step for s in defn.steps if s.reconcile}
        cps = await self.co.load_checkpoints(cl)
        ctx: dict[str, Any] = {"input": cl.input, "steps": {sid: {"output": cp["output"] or {}} for sid, cp in cps.items() if cp["state"] in ("SUCCEEDED", "SKIPPED")}}
        try:
            await self._open_intent_gate(cl, by_id)           # abandoned in-flight operations => reconcile before anything else
            for sid in order:
                if sid in on_demand: continue
                cp = cps.get(sid)
                if cp and cp["state"] in ("SUCCEEDED", "SKIPPED"): continue
                await self._boundary(cl, cancel)
                step = by_id[sid]
                if step.when is not None and not evaluate(step.when, ctx):
                    await self.co.record_step(cl, sid, "SKIPPED", {}, "STEP_SKIPPED"); ctx["steps"][sid] = {"output": {}}; continue
                out = await self._execute_step(cl, defn, step, ctx, cps)
                ctx["steps"][sid] = {"output": out}
                if step.action == "verify.check":
                    for m in defn.steps:
                        if m.mutation == "mutating" and m.verification_step == sid:
                            it = await self.co.get_intent(cl, m.id)
                            if it and it["state"] in ("IN_FLIGHT", "UNCERTAIN"):
                                await self.co.set_intent_state(cl, it["id"], IntentState.COMMITTED_VERIFIED, verification=sanitize(out), step_id=m.id)
            outputs = {k: resolve(v, ctx, strict=False) for k, v in defn.outputs.items()}
            if any(outputs.get(k) is None for k in defn.output_schema if defn.output_schema[k].required):
                raise PilotError(EC.INVALID_RESPONSE, "required output missing at completion")
            await self.co.transition(cl, ExecState.SUCCEEDED, event_type="EXECUTION_SUCCEEDED", output=carry(outputs))
            return "SUCCEEDED"
        except Yield as y:
            return str(y)
        except StopRequested as s:
            to = ExecState.SUCCEEDED if s.outcome == "succeeded" else ExecState.FAILED
            await self.co.transition(cl, to, event_type="EXECUTION_STOPPED", error_category=None if to == ExecState.SUCCEEDED else s.category, error_message=s.message, details={"safe_stop": True})
            return to.value
        except ReconciliationRequired as r:
            await self.co.transition(cl, ExecState.RECONCILIATION_REQUIRED, event_type="RECONCILIATION_REQUIRED", error_category="RECONCILIATION_REQUIRED", error_message=r.reason, details=sanitize(r.details))
            return "RECONCILIATION_REQUIRED"
        except BindingError as e:
            await self.co.transition(cl, ExecState.FAILED, event_type="EXECUTION_FAILED", error_category="INVALID_BINDING", error_message=str(e)); return "FAILED"
        except PilotError as e:                                # failure not tied to a retry policy (e.g. validation of outputs)
            await self.co.transition(cl, ExecState.FAILED, event_type="EXECUTION_FAILED", error_category=str(e.category), error_message=e.message); return "FAILED"

    async def _boundary(self, cl: Claim, cancel: dict):
        """Step boundary: honour cancellation / deadline. Open consequential operations force reconciliation instead of a plain cancel."""
        async with self.co.engine.connect() as c:
            from sqlalchemy import text
            r = (await c.execute(text("SELECT cancel_requested, (deadline_at < now()) AS late, (SELECT count(*) FROM operation_intents WHERE execution_id=:e AND state IN ('IN_FLIGHT','UNCERTAIN')) AS open_ops FROM executions WHERE id=:e"), dict(e=cl.execution_id))).one()
        if r.cancel_requested or cancel["v"]:
            if r.open_ops: raise ReconciliationRequired("cancel requested while an external operation is unresolved", {"open_ops": r.open_ops})
            await self.co.transition(cl, ExecState.CANCELLED, event_type="EXECUTION_CANCELLED"); raise Yield("CANCELLED")
        if r.late:
            if r.open_ops: raise ReconciliationRequired("deadline reached while an external operation is unresolved", {"open_ops": r.open_ops})
            await self.co.transition(cl, ExecState.FAILED, event_type="EXECUTION_FAILED", error_category="TIMEOUT", error_message="execution deadline exceeded"); raise Yield("FAILED")

    async def _open_intent_gate(self, cl: Claim, by_id: dict):
        """After a (re)claim: any intent left IN_FLIGHT/UNCERTAIN is reconciled at the owning step (handled in _execute_mutating)."""
        return None

    # ------------------------------------------------------------------------------------------------ step execution
    async def _execute_step(self, cl: Claim, defn: WorkflowDefinition, step, ctx: dict, cps: dict) -> dict:
        if isinstance(step, ValidateStep):
            for a in step.assertions:
                if not evaluate(a, ctx):
                    await self.co.record_step(cl, step.id, "FAILED", {}, "STEP_FAILED")
                    raise StopRequested("failed", "VALIDATION", step.failure_message)
            await self.co.record_step(cl, step.id, "SUCCEEDED", {}, "STEP_SUCCEEDED"); return {}
        if isinstance(step, ClaimIdentityStep):
            key = identity_key(str(resolve(step.value, ctx)), str(resolve(step.scope, ctx)))
            holder = await self.co.claim_identity(cl, key, str(resolve(defn.business_key, ctx)))
            if holder is not None:
                await self.co.record_step(cl, step.id, "FAILED", {}, "STEP_FAILED")
                raise StopRequested("failed", "CONFLICT", f"{holder} is already registered or being registered under this tax number; human review required")
            await self.co.record_step(cl, step.id, "SUCCEEDED", {}, "STEP_SUCCEEDED"); return {}
        if isinstance(step, BranchStep):
            out = sanitize(branch_decision(step, ctx)); await self.co.record_step(cl, step.id, "SUCCEEDED", out, "STEP_SUCCEEDED"); return out
        if isinstance(step, DataTransformStep):
            try: out = {name: apply_transform(t, ctx) for name, t in step.transforms.items()}
            except TransformError as e:
                await self.co.record_step(cl, step.id, "FAILED", {}, "STEP_FAILED")
                raise StopRequested("failed", "VALIDATION", f"transformation failed: {e}") from e
            await self.co.record_step(cl, step.id, "SUCCEEDED", carry(out), "STEP_SUCCEEDED"); return out
        if isinstance(step, StopStep):
            raise StopRequested(step.outcome, step.category, step.message)
        if isinstance(step, RequireReconciliationStep):
            raise ReconciliationRequired(step.reason)
        if isinstance(step, VerifyStep):
            for chk in step.checks:
                if not evaluate(chk, ctx):
                    await self.co.record_step(cl, step.id, "FAILED", {}, "STEP_FAILED")
                    await self._fail_verification(cl, step, ctx)
            out = {k: resolve(v, ctx, strict=False) for k, v in step.output_map.items()}
            await self.co.record_step(cl, step.id, "SUCCEEDED", carry(out), "VERIFICATION_PASSED"); return out
        if step.mutation == "mutating":
            return await self._execute_mutating(cl, defn, step, ctx, cps)
        return await self._with_retries(cl, step, ctx, cps, mutating=False)

    async def _fail_verification(self, cl: Claim, step: VerifyStep, ctx: dict):
        """A failed verification of a mutation means the true state is not established: never SUCCEEDED, never silently retried."""
        for sid, it in (await self._intents(cl)).items():
            await self.co.set_intent_state(cl, it["id"], IntentState.UNCERTAIN, verification={"failed_verification": step.id}, step_id=sid) if it["state"] == "IN_FLIGHT" else None
        raise ReconciliationRequired(f"verification {step.id} failed: {step.failure_message}")

    async def _intents(self, cl: Claim) -> dict:
        from sqlalchemy import text
        async with self.co.engine.connect() as c:
            rows = (await c.execute(text("SELECT id::text, step_id, state FROM operation_intents WHERE execution_id=:e"), dict(e=cl.execution_id))).all()
        return {r.step_id: dict(id=r.id, state=r.state) for r in rows}

    async def _connection(self, step) -> ConnectionInfo:
        if self.connection_gate is not None:                    # managed connections: re-checked before every call
            assert self._cl is not None
            return await self.connection_gate(self._cl, step)
        return self.connections[step.connection]

    async def _call(self, step, ctx: dict, authorize: Callable[[list[dict]], Awaitable[None]] | None = None) -> dict:
        timeout = step.timeout.step_timeout_s
        conn = await self._connection(step)
        if isinstance(step, DocumentCheckStep):
            return await asyncio.wait_for(self._check_documents(conn, step, ctx), timeout + 2)
        if isinstance(step, ApiRequestStep):
            if authorize is not None: await authorize([])        # single-use approval is spent immediately before the request
            return await asyncio.wait_for(self.http.execute(conn, step, ctx, timeout), timeout + 2)
        assert isinstance(step, BrowserSessionStep)
        rc = None
        if self.recovery_policy.mode != "off":
            cl, lost = self._cl, self.lost
            assert cl is not None and lost is not None          # set by _run_guarded before any step
            rc = RecoveryContext(tenant=cl.tenant_id, connection=step.connection, workflow_version=cl.workflow_version_id, step_id=step.id, mutating_step=step.mutation == "mutating",
                                 intent_open=step.mutation == "mutating",          # _call is reached for mutating steps only after the intent was set IN_FLIGHT
                                 lease_ok=(lambda: not lost.is_set()), policy=self.recovery_policy, proposer=self.proposer, cache=self.rcache)
            if self.mappings_enabled:
                scope = dict(tenant=cl.tenant_id, connection=step.connection, workflow_version_id=cl.workflow_version_id, step_id=step.id)
                rc.mappings = lambda: registry.active_mappings(self.co.engine, policy_version=self.recovery_policy.version, **scope)        # read fresh on every use: revocation is immediate
                rc.request_sink = lambda items: registry.record_requests(self.co.engine, workflow_id=cl.workflow_id, execution_id=cl.execution_id, items=items, **scope)

        async def fetch(op: OpUploadDocuments, doc: dict) -> bytes:          # the source passes the same connection gate as any other call
            source = DocumentCheckStep(id=step.id, action="document.check", connection=op.source, supplier=op.supplier, manifest=op.documents,
                                       content_path=op.content_path, allowed_types=[doc["doc_type"]], max_bytes=op.max_bytes)
            src = await self._connection(source)
            return await self._document(src, source, str(resolve(op.supplier, ctx)), doc)

        return await asyncio.wait_for(run_session(self.browser, conn, step, ctx, self.hosts, rc, authorize, fetch), timeout + 5)

    async def _document(self, conn: ConnectionInfo, step: DocumentCheckStep, supplier: str, doc: dict) -> bytes:
        data = await self.http.fetch_document(conn, step.content_path, {"id": supplier, "doc_id": doc["doc_id"]}, max_bytes=step.max_bytes, timeout_s=step.timeout.step_timeout_s)
        documents.check_content(doc, data, max_bytes=step.max_bytes)
        return data

    async def _check_documents(self, conn: ConnectionInfo, step: DocumentCheckStep, ctx: dict) -> dict:
        supplier = str(resolve(step.supplier, ctx))
        files = documents.check_manifest(resolve(step.manifest, ctx), allowed=step.allowed_types, required=step.required_types, max_files=step.max_files, max_bytes=step.max_bytes)
        held = [(doc["sha256"], doc["content_type"], await self._document(conn, step, supplier, doc)) for doc in files]
        assert self._cl is not None          # set by _run_guarded before any step
        await self.co.keep_documents(self._cl.tenant_id, held)
        return {"files": files, "count": len(files), "fingerprint": fingerprint([[d["doc_type"], d["sha256"]] for d in files])}

    def _backoff(self, step, n: int) -> float:
        return min(step.retry.backoff_max_s, step.retry.backoff_base_s * (2 ** (n - 1))) * (0.85 + 0.3 * random.random())

    async def _with_retries(self, cl: Claim, step, ctx: dict, cps: dict, *, mutating: bool, intent: dict | None = None,
                            authorize: Callable[[list[dict]], Awaitable[None]] | None = None) -> dict:
        """One attempt per run() call; between attempts the execution waits in RETRY_WAIT (durable timing)."""
        aid, n = await self.co.begin_attempt(cl, step.id)
        try:
            out = carry(await self._call(step, ctx, authorize), mutation_possible=mutating)
        except ApprovalNeeded:
            await self.co.finish_attempt(cl, step.id, aid, state="FAILED", step_state="FAILED", error_category=str(EC.APPROVAL_REQUIRED), error_message="paused for review")
            if intent: await self.co.set_intent_state(cl, intent["id"], IntentState.NOT_EXECUTED, attempt_id=aid, step_id=step.id)
            raise
        except asyncio.TimeoutError:
            err = PilotError(EC.UNCERTAIN_OUTCOME if mutating else EC.TRANSIENT, "step timeout", mutation_possible=mutating)
            return await self._after_error(cl, step, aid, n, err, mutating, intent)
        except PilotError as e:
            return await self._after_error(cl, step, aid, n, e, mutating, intent)
        except asyncio.CancelledError:
            raise
        except Exception as e:                                         # unexpected: classify conservatively
            err = PilotError(EC.INTERNAL, f"{type(e).__name__}: {str(e)[:100]}", mutation_possible=mutating)
            return await self._after_error(cl, step, aid, n, err, mutating, intent)
        await self.co.finish_attempt(cl, step.id, aid, state="SUCCEEDED", step_state="SUCCEEDED", output=out)
        await self.co.add_evidence(cl, step_id=step.id, attempt_id=aid, kind="observation", summary={"step": step.id, "attempt": n, "result": sanitize(out)}, retention_days=self.evidence_days)
        return out

    async def _after_error(self, cl: Claim, step, aid: str, n: int, e: PilotError, mutating: bool, intent: dict | None) -> dict:
        cat = e.category
        summary = {"step": step.id, "attempt": n, "category": str(cat), "message": e.message[:160], "mutation_possible": e.mutation_possible, **({"guard": sanitize(e.details)} if e.details else {})}
        if mutating and e.mutation_possible:
            await self.co.finish_attempt(cl, step.id, aid, state="UNCERTAIN", step_state="UNCERTAIN", error_category=str(cat), error_message=e.message)
            await self.co.add_evidence(cl, step_id=step.id, attempt_id=aid, kind="error", summary=summary, retention_days=self.evidence_days)
            if intent: await self.co.set_intent_state(cl, intent["id"], IntentState.UNCERTAIN, attempt_id=aid, step_id=step.id)
            raise _Uncertain()
        retryable = cat in step.retry.retry_on and n < step.retry.max_attempts
        await self.co.finish_attempt(cl, step.id, aid, state="FAILED", step_state="FAILED", error_category=str(cat), error_message=e.message,
                                     retry_in_s=self._backoff(step, n) if retryable else None)
        await self.co.add_evidence(cl, step_id=step.id, attempt_id=aid, kind="error", summary=summary, retention_days=self.evidence_days)
        if mutating and intent:
            await self.co.set_intent_state(cl, intent["id"], IntentState.REJECTED if cat in (EC.REJECTED, EC.CONFLICT, EC.VALIDATION) else IntentState.NOT_EXECUTED, attempt_id=aid, step_id=step.id)
        if retryable:
            await self.co.transition(cl, ExecState.RETRY_WAIT, event_type="RETRY_SCHEDULED", step_id=step.id, retry_in_s=self._backoff(step, n), details={"attempt": n, "category": str(cat)})
            raise Yield("RETRY_WAIT")
        await self.co.transition(cl, ExecState.FAILED, event_type="EXECUTION_FAILED", step_id=step.id, error_category=str(cat), error_message=e.message, details={"attempts": n})
        raise Yield("FAILED")

    # ------------------------------------------------------------------------------------------------ mutating steps
    async def _execute_mutating(self, cl: Claim, defn: WorkflowDefinition, step, ctx: dict, cps: dict) -> dict:
        bk = str(resolve(step.idempotency.business_key, ctx))
        fp = fingerprint({"step": step.id, "bk": bk, "ctx_in": _step_inputs(step, ctx)})
        idem = f"{cl.tenant_id}:{defn.workflow_id}:{step.id}:{bk}" if step.idempotency.strategy in ("natural_key", "header_key") else None
        intent: dict = await self.co.ensure_intent(cl, step_id=step.id, connection=step.connection, mutation=f"{step.action}:{step.id}", fingerprint=fp, idempotency_key=idem, business_key=bk)
        if intent["input_fingerprint"] != fp:
            raise ReconciliationRequired("operation intent fingerprint differs from current inputs (inputs changed since the intent was recorded)", {"step": step.id})
        prior_attempts = (cps.get(step.id) or {}).get("attempt_count", 0)
        policy = await approvals.required_policy(self.co.engine, cl.tenant_id, cl.workflow_id, step.id, ctx)
        grant = await approvals.live_approval(self.co.engine, cl, step.id)
        if grant and grant["status"] != "APPROVED": grant = None
        if grant and policy is not None and approvals.identity(policy) != approvals.identity(grant["policy"]):   # a policy was added or changed since the decision
            await approvals.supersede(self.co, cl, grant["id"], "the applicable approval policies changed")
            raise StopRequested("failed", "APPROVAL_INVALID", "approval policy changed after the request; submit again for a new review")
        policy = (grant["policy"] if grant else policy)
        live = ctx
        if grant:
            assert policy is not None                                                # resumed after a decision: re-read the applications, never trust the paused snapshot
            live = await self._live_context(cl, defn, step, ctx, cps, policy["bind"])
            conn = await self._connection(step)
            operation, payload = approvals.describe(step, live, policy["bind"])
            if approvals.request_digest(cl, step, conn, bk, operation, payload, grant["mappings"], policy) != grant["digest"]:
                await approvals.supersede(self.co, cl, grant["id"], "live data differs from what was approved")
                raise StopRequested("failed", "APPROVAL_INVALID", "the data changed after approval; submit again for a new review")
        need_reconcile = intent["state"] in ("IN_FLIGHT", "UNCERTAIN") or prior_attempts > 0 or grant is not None
        if need_reconcile:
            det = await self._reconcile(cl, defn, step, live, intent)
            if det[0] == "COMMITTED":
                if grant: await approvals.supersede(self.co, cl, grant["id"], "the operation is already applied")
                return await self._adopt(cl, step, intent, det[1])
            # ABSENT: fall through to a safe (re)attempt
        if policy is not None and grant is None:
            await self._pause(cl, step, ctx, intent, bk, policy, [])

        async def authorize(mappings: list[dict]) -> None:
            if grant is None:
                if mappings: raise ApprovalNeeded(mappings)
                return
            if faithful(mappings) != grant["mappings"]: raise ApprovalNeeded(mappings)      # mapping, control or value differs from what was reviewed
            await approvals.consume(self.co, cl, grant["id"], grant["digest"])

        ctx = live
        await self.co.heartbeat(cl)                               # confirm lease ownership immediately before the consequential action
        await self._boundary(cl, {"v": False})
        await self.co.set_intent_state(cl, intent["id"], IntentState.IN_FLIGHT, step_id=step.id)
        if "before_mutation" in self.hooks: await self.hooks["before_mutation"](step.id, cl)
        try:
            out = await self._with_retries(cl, step, ctx, cps, mutating=True, intent=intent, authorize=authorize)
        except ApprovalNeeded as e:
            await self._pause(cl, step, ctx, intent, bk, approvals.MAPPED_POLICY if policy is None else {**policy, "requires_distinct": True}, e.mappings)
        except _Uncertain:
            found = await self.co.get_intent(cl, step.id)
            assert found is not None          # written before the mutation was attempted
            intent = found
            det = await self._reconcile(cl, defn, step, ctx, intent)
            if det[0] == "COMMITTED":
                return await self._adopt(cl, step, intent, det[1])
            # ABSENT after an uncertain failure: bounded retry through the durable retry wait
            n = (await self.co.load_checkpoints(cl)).get(step.id, {}).get("attempt_count", 1)
            if n >= step.retry.max_attempts:
                await self.co.transition(cl, ExecState.FAILED, event_type="EXECUTION_FAILED", step_id=step.id, error_category="UNCERTAIN_OUTCOME", error_message="retries exhausted; mutation established as not applied", details={"attempts": n})
                raise Yield("FAILED") from None
            await self.co.transition(cl, ExecState.RETRY_WAIT, event_type="RETRY_SCHEDULED", step_id=step.id, retry_in_s=self._backoff(step, n), details={"attempt": n, "after_reconciliation": "ABSENT"})
            raise Yield("RETRY_WAIT") from None
        if "after_mutation" in self.hooks: await self.hooks["after_mutation"](step.id, cl)
        return out

    async def _pause(self, cl: Claim, step, ctx: dict, intent: dict, bk: str, policy: dict, mappings: list[dict]) -> None:
        conn = await self._connection(step)
        operation, payload = approvals.describe(step, ctx, policy["bind"])
        await approvals.request_and_pause(self.co, cl, step=step, intent_id=intent["id"], conn=conn, business_key=bk, operation=operation, payload=payload, mappings=mappings, policy=policy)
        raise Yield("AWAITING_APPROVAL")

    async def _live_context(self, cl: Claim, defn: WorkflowDefinition, step, ctx: dict, cps: dict, bind: list[str]) -> dict:
        """Re-run the read-only steps the operation's data comes from, without rewriting checkpoints, and re-check validations over them."""
        from pilot.workflows.conditions import refs_in
        by_id = {s.id: s for s in defn.steps}
        need: set[str] = set()
        todo = approvals.data_refs(step, bind)
        while todo:
            ref = todo.pop()
            sid = ref.split(".")[1] if ref.startswith("steps.") else ""
            src = by_id.get(sid)
            if src is None or sid in need or src.mutation == "mutating": continue
            need.add(sid)
            if isinstance(src, DataTransformStep): todo += refs_in(list(src.transforms.values()))
            if isinstance(src, DocumentCheckStep): todo += refs_in([src.supplier, src.manifest])
        live: dict = {"input": ctx["input"], "steps": dict(ctx["steps"])}
        order, _ = topo_order(defn)
        for sid in order:
            src = by_id[sid]
            if sid in need and ctx["steps"].get(sid, {}).get("output"):
                if isinstance(src, DataTransformStep):
                    try: live["steps"][sid] = {"output": {n: apply_transform(t, live) for n, t in src.transforms.items()}}
                    except TransformError as e: raise StopRequested("failed", "APPROVAL_INVALID", f"data changed after approval: {e}") from e
                elif isinstance(src, (ApiRequestStep, BrowserSessionStep, DocumentCheckStep)):
                    try: live["steps"][sid] = {"output": carry(await self._call(src, live))}
                    except (PilotError, asyncio.TimeoutError) as e:
                        cat = e.category if isinstance(e, PilotError) else EC.TIMEOUT
                        if cat in (EC.NETWORK, EC.TRANSIENT, EC.RATE_LIMITED, EC.BROWSER_CRASH, EC.TIMEOUT):
                            await self.co.transition(cl, ExecState.RETRY_WAIT, event_type="RETRY_SCHEDULED", step_id=sid, retry_in_s=self._backoff(src, 1), details={"revalidation": True})
                            raise Yield("RETRY_WAIT") from e
                        raise
            elif isinstance(src, ValidateStep) and any(ref.startswith("steps.") and ref.split(".")[1] in need for ref in refs_in(src.assertions)):
                if not all(evaluate(a, live) for a in src.assertions): raise StopRequested("failed", "APPROVAL_INVALID", f"precondition no longer holds: {src.failure_message}")
        return live

    async def _adopt(self, cl: Claim, step, intent: dict, adopted: dict) -> dict:
        cur = await self.co.get_intent(cl, step.id)
        assert cur is not None
        if cur["state"] in ("PLANNED", "NOT_EXECUTED", "REJECTED"):          # record exists though PILOT never marked the mutation in flight: adopt, do not mutate
            await self.co.set_intent_state(cl, cur["id"], IntentState.IN_FLIGHT, step_id=step.id)
        out = {**adopted, "_reconciled": True}
        await self.co.record_step(cl, step.id, "SUCCEEDED", carry(out), "STEP_SUCCEEDED_VIA_RECONCILIATION")
        return out

    async def _reconcile(self, cl: Claim, defn: WorkflowDefinition, step, ctx: dict, intent: dict) -> tuple[str, dict]:
        """Read the external state through the authorized read step and decide: COMMITTED / ABSENT / raise RECONCILIATION_REQUIRED."""
        rec = step.reconcile
        read = next(s for s in defn.steps if s.id == rec.read_step)
        aid, n = await self.co.begin_attempt(cl, read.id)
        try:
            out = carry(await self._call(read, ctx))
        except (PilotError, asyncio.TimeoutError) as e:
            cat = e.category if isinstance(e, PilotError) else EC.TIMEOUT
            await self.co.finish_attempt(cl, read.id, aid, state="FAILED", step_state="FAILED", error_category=str(cat), error_message=str(e)[:120])
            await self.co.add_reconciliation(cl, intent["id"], "INDETERMINATE", {"read_failed": str(cat)})
            if cat in (EC.NETWORK, EC.TRANSIENT, EC.RATE_LIMITED, EC.BROWSER_CRASH, EC.TIMEOUT) and n < read.retry.max_attempts + 2:
                await self.co.transition(cl, ExecState.RETRY_WAIT, event_type="RETRY_SCHEDULED", step_id=read.id, retry_in_s=self._backoff(read, n), details={"reconciliation_read": True})
                raise Yield("RETRY_WAIT") from None
            raise ReconciliationRequired(f"cannot read external state to reconcile: {cat}", {"step": step.id}) from None
        await self.co.finish_attempt(cl, read.id, aid, state="SUCCEEDED", step_state="SUCCEEDED", output=out)
        rctx = {"input": ctx["input"], "steps": {**ctx["steps"], read.id: {"output": out}}}
        if evaluate(rec.committed_when, rctx):
            adopted = {k: resolve(v, rctx, strict=False) for k, v in rec.adopt.items()}
            await self.co.add_reconciliation(cl, intent["id"], "COMMITTED", sanitize({"read": out}))
            return "COMMITTED", adopted
        if evaluate(rec.absent_when, rctx):
            await self.co.add_reconciliation(cl, intent["id"], "ABSENT", sanitize({"read": out}))
            if intent["state"] in ("IN_FLIGHT", "UNCERTAIN"): await self.co.set_intent_state(cl, intent["id"], IntentState.NOT_EXECUTED, step_id=step.id)
            return "ABSENT", {}
        await self.co.add_reconciliation(cl, intent["id"], "CONFLICT", sanitize({"read": out}))
        if intent["state"] == "IN_FLIGHT": await self.co.set_intent_state(cl, intent["id"], IntentState.UNCERTAIN, step_id=step.id)
        raise ReconciliationRequired("external state is neither the intended result nor absent (conflict or ambiguity)", {"step": step.id})


class _Uncertain(Exception):
    pass


def branch_decision(step: BranchStep, ctx: dict) -> dict:
    """First true case wins. The values actually consulted are stored with the decision: a restart reuses the checkpoint, never re-decides."""
    from pilot.workflows.conditions import refs_in
    label, seen = step.default, {}
    for name, cond in step.cases:
        matched = evaluate(cond, ctx)
        seen.update({r: _walk(ctx, r) for r in refs_in(cond)})
        if matched: label = name; break
    return {"branch": label, "evidence": seen}


def _step_inputs(step, ctx: dict) -> Any:
    """Resolved inputs that define WHAT the mutation will do (fingerprint input)."""
    from pilot.workflows.conditions import refs_in
    vals = {}
    for r in sorted(set(refs_in(step.model_copy(update={"reconcile": None})))):
        vals[r] = _walk(ctx, r)
    return vals


def _walk(ctx: dict, ref: str):
    cur: Any = ctx
    for p in ref.split("."):
        cur = cur[p] if isinstance(cur, dict) and p in cur else None
        if cur is None: return None
    return cur
