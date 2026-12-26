"""Structured execution summaries for operators and a future frontend. Every value is read from persisted records; absent facts are null."""
from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

def waiting_on(table: str) -> str:
    """SQL column: why a queued execution is not being claimed. The holder is always an execution of the same tenant."""
    return f"""(SELECT jsonb_build_object('reason', 'business_key_held', 'execution_id', h.id::text, 'state', h.state) FROM executions h
      WHERE {table}.state = 'PENDING' AND h.tenant_id = {table}.tenant_id AND h.workflow_id = {table}.workflow_id AND h.business_key = {table}.business_key AND h.id <> {table}.id
        AND h.state IN ('RUNNING','RETRY_WAIT','AWAITING_APPROVAL','RECONCILIATION_REQUIRED') AND NOT (h.state = 'RUNNING' AND h.lease_expires_at < now())
      LIMIT 1) AS waiting_on"""


HEAD = f"""SELECT e.id::text, e.workflow_id, v.version AS workflow_version, v.definition, e.state, e.business_key, e.trigger_source, e.trigger_id::text, e.connection_pins,
  e.error_category AS failure_class, e.error_message, e.output, e.claim_count, e.created_at::text, e.finished_at::text,
  EXTRACT(EPOCH FROM (e.first_claimed_at - e.created_at))::float AS queue_wait_s, EXTRACT(EPOCH FROM (e.finished_at - e.created_at))::float AS duration_s,
  {waiting_on("e")}
  FROM executions e JOIN workflow_versions v ON v.id = e.workflow_version_id AND v.tenant_id = e.tenant_id WHERE e.tenant_id = :t"""


def _brief(r: Any) -> dict:
    d = dict(r._mapping); d.pop("definition")
    return d


async def listing(engine: AsyncEngine, tenant_id: str, *, state: str | None = None, workflow_id: str | None = None, limit: int = 50) -> list[dict]:
    q = HEAD + " AND (CAST(:s AS text) IS NULL OR e.state=:s) AND (CAST(:w AS text) IS NULL OR e.workflow_id=:w) ORDER BY e.created_at DESC LIMIT :l"
    async with engine.connect() as c:
        return [_brief(r) for r in await c.execute(text(q), dict(t=tenant_id, s=state, w=workflow_id, l=limit))]


async def detail(engine: AsyncEngine, tenant_id: str, execution_id: str) -> dict | None:
    async with engine.connect() as c:
        head = (await c.execute(text(HEAD + " AND e.id=CAST(:e AS uuid)"), dict(t=tenant_id, e=execution_id))).first()
        if not head: return None
        p = dict(t=tenant_id, e=execution_id)
        scope = "WHERE execution_id=CAST(:e AS uuid) AND tenant_id=:t"
        steps = (await c.execute(text(f"SELECT step_id, state, output, attempt_count, error_category FROM step_executions {scope} ORDER BY updated_at"), p)).all()
        attempts = (await c.execute(text(f"SELECT step_id, attempt_no, state, error_category, started_at::text, finished_at::text FROM step_attempts {scope} ORDER BY started_at"), p)).all()
        intents = (await c.execute(text(f"SELECT step_id, state, business_key FROM operation_intents {scope}"), p)).all()
        recs = (await c.execute(text("SELECT i.step_id, r.seq, r.determination, r.created_at::text FROM reconciliation_records r JOIN operation_intents i ON i.id=r.intent_id WHERE r.execution_id=CAST(:e AS uuid) AND r.tenant_id=:t ORDER BY r.created_at"), p)).all()
        evidence = (await c.execute(text(f"SELECT step_id, kind, count(*) AS n FROM evidence {scope} GROUP BY step_id, kind ORDER BY step_id, kind"), p)).all()
        conns = {r.name: {"connector": r.connector, "version": r.version, "status": r.status} for r in await c.execute(text("SELECT name, connector, version, status FROM connections WHERE tenant_id=:t"), dict(t=tenant_id))}
    definition = {s["id"]: s for s in head.definition["steps"]}
    out = _brief(head)
    out["steps"] = []
    for s in steps:
        name = definition.get(s.step_id, {}).get("connection")
        mine = [dict(a._mapping) for a in attempts if a.step_id == s.step_id]
        out["steps"].append({"step_id": s.step_id, "state": s.state, "action": definition.get(s.step_id, {}).get("action"), "connection": name,
                             "connector": conns.get(name, {}).get("connector") if name else None, "attempts": mine,
                             "retry_reasons": [a["error_category"] for a in mine if a["error_category"]],
                             "recovery": [{"outcome": t.get("outcome"), "tier": t.get("tier")} for t in (s.output or {}).get("_recovery", []) if isinstance(t, dict)],
                             "reconciled": bool((s.output or {}).get("_reconciled"))})
    running = [a.step_id for a in attempts if a.state == "RUNNING"]
    out["current_step"] = running[-1] if running and head.finished_at is None else None
    out["branches"] = {s.step_id: s.output for s in steps if definition.get(s.step_id, {}).get("action") == "control.branch" and s.output}
    out["connections"] = {n: {**conns.get(n, {}), "pinned_version": v} for n, v in head.connection_pins.items()}
    out["intents"] = [dict(i._mapping) for i in intents]
    out["reconciliation"] = [dict(r._mapping) for r in recs]
    out["evidence"] = [dict(e._mapping) for e in evidence]
    return out
