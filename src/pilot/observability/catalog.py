"""Read models for a frontend: workflow catalog and graph, paginated history and inboxes, outcome statistics. Tenant-scoped SELECTs only.
Never returns credential names, approval digests or anything the evaluator uses."""
from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from pilot.approvals.service import WORKFLOW_VERSION
from pilot.observability.summary import waiting_on


async def _page(engine: AsyncEngine, columns: str, source: str, order: str, params: dict[str, Any], limit: int, offset: int) -> dict:
    """`columns`, `source` and `order` are constants of this module; every value travels as a bound parameter."""
    async with engine.connect() as c:
        total: int = (await c.execute(text(f"SELECT count(*) FROM {source}"), params)).scalar_one()
        rows = (await c.execute(text(f"SELECT {columns} FROM {source} ORDER BY {order} LIMIT :l OFFSET :o"), {**params, "l": limit, "o": offset})).all()
    return {"items": [dict(r._mapping) for r in rows], "total": total, "limit": limit, "offset": offset}


async def history(engine: AsyncEngine, tenant: str, *, workflow_id: str | None, state: str | None, business_key: str | None, limit: int, offset: int) -> dict:
    return await _page(engine, f"""id::text, workflow_id, business_key, state, output->>'result' AS result, error_category, trigger_source, created_at::text, finished_at::text,
                       EXTRACT(EPOCH FROM (finished_at - created_at))::float AS duration_s, {waiting_on("executions")}""",
                       """executions WHERE tenant_id=:t AND (CAST(:w AS text) IS NULL OR workflow_id=:w) AND (CAST(:s AS text) IS NULL OR state=:s)
                          AND (CAST(:b AS text) IS NULL OR business_key=:b)""", "created_at DESC, id", dict(t=tenant, w=workflow_id, s=state, b=business_key), limit, offset)


async def approval_inbox(engine: AsyncEngine, tenant: str, *, status: str | None, limit: int, offset: int) -> dict:
    return await _page(engine, f"""id::text, execution_id::text, workflow_id, {WORKFLOW_VERSION}, step_id, business_key, operation, connection, connector, connection_version, payload, mappings, risk,
                       policy->>'name' AS policy, requires_distinct, initiator, status, created_at::text, expires_at::text, decided_by_name, decided_at::text, reason""",
                       "approvals WHERE tenant_id=:t AND (CAST(:s AS text) IS NULL OR status=:s)", "created_at DESC, id", dict(t=tenant, s=status), limit, offset)


async def exception_inbox(engine: AsyncEngine, tenant: str, *, status: str | None, limit: int, offset: int) -> dict:
    return await _page(engine, "id::text, execution_id::text, workflow_id, step_id, category, business_key, status, completed, pending, uncertain, options, created_at::text, updated_at::text",
                       "exceptions WHERE tenant_id=:t AND (CAST(:s AS text) IS NULL OR status=:s)", "updated_at DESC, id", dict(t=tenant, s=status), limit, offset)


async def workflows(engine: AsyncEngine, tenant: str) -> list[dict]:
    async with engine.connect() as c:
        rows = (await c.execute(text("""SELECT DISTINCT ON (workflow_id) workflow_id, version AS published_version, definition->>'name' AS name,
              definition->>'description' AS description, definition->'input_schema' AS inputs, published_at::text,
              (SELECT count(*) FROM workflow_versions x WHERE x.tenant_id=v.tenant_id AND x.workflow_id=v.workflow_id) AS versions
              FROM workflow_versions v WHERE tenant_id=:t AND status='published' ORDER BY workflow_id, version DESC"""), dict(t=tenant))).all()
        counts = (await c.execute(text("SELECT workflow_id, state, count(*) AS n FROM executions WHERE tenant_id=:t GROUP BY workflow_id, state"), dict(t=tenant))).all()
    return [{**dict(r._mapping), "executions": {x.state: x.n for x in counts if x.workflow_id == r.workflow_id}} for r in rows]


async def graph(engine: AsyncEngine, tenant: str, workflow_id: str, version: int) -> dict | None:
    async with engine.connect() as c:
        r = (await c.execute(text("SELECT version, status, content_hash, definition FROM workflow_versions WHERE tenant_id=:t AND workflow_id=:w AND version=:v"),
                             dict(t=tenant, w=workflow_id, v=version))).first()
        if not r: return None
        gated = {x.step_id: x.name for x in await c.execute(text("SELECT step_id, name FROM approval_policies WHERE tenant_id=:t AND workflow_id=:w AND enabled ORDER BY name DESC"),
                                                            dict(t=tenant, w=workflow_id))}
    on_demand = {s["reconcile"]["read_step"] for s in r.definition["steps"] if s.get("reconcile")}
    nodes = [{"id": s["id"], "action": s["action"], "description": s.get("description", ""), "connection": s.get("connection"), "mutating": s.get("mutation") == "mutating",
              "conditional": s.get("when") is not None, "reconciliation_read": s["id"] in on_demand, "approval_policy": gated.get(s["id"])} for s in r.definition["steps"]]
    return {"workflow_id": workflow_id, "version": r.version, "status": r.status, "content_hash": r.content_hash, "nodes": nodes,
            "edges": [[d, s["id"]] for s in r.definition["steps"] for d in s.get("depends_on", [])]}


async def statistics(engine: AsyncEngine, tenant: str) -> dict:
    async with engine.connect() as c:
        states = (await c.execute(text("SELECT workflow_id, state, count(*) AS n FROM executions WHERE tenant_id=:t GROUP BY workflow_id, state"), dict(t=tenant))).all()
        outcomes = (await c.execute(text("""SELECT workflow_id, COALESCE(output->>'result', 'unspecified') AS result, count(*) AS n FROM executions
              WHERE tenant_id=:t AND state='SUCCEEDED' GROUP BY 1, 2"""), dict(t=tenant))).all()
        failures = (await c.execute(text("SELECT workflow_id, COALESCE(error_category, 'unspecified') AS category, count(*) AS n FROM executions WHERE tenant_id=:t AND state='FAILED' GROUP BY 1, 2"), dict(t=tenant))).all()
        helped = (await c.execute(text("""SELECT e.workflow_id, EXISTS(SELECT 1 FROM approvals a WHERE a.execution_id=e.id AND a.status='CONSUMED') AS approved, count(*) AS n
              FROM executions e WHERE e.tenant_id=:t AND e.state='SUCCEEDED' GROUP BY 1, 2"""), dict(t=tenant))).all()
        timing = (await c.execute(text("""SELECT workflow_id, avg(d)::float AS mean_s, percentile_cont(0.5) WITHIN GROUP (ORDER BY d)::float AS p50_s,
              percentile_cont(0.95) WITHIN GROUP (ORDER BY d)::float AS p95_s FROM (SELECT workflow_id, EXTRACT(EPOCH FROM (finished_at - created_at))::float AS d
              FROM executions WHERE tenant_id=:t AND finished_at IS NOT NULL) x GROUP BY workflow_id"""), dict(t=tenant))).all()
        determinations = (await c.execute(text("""SELECT e.workflow_id, r.determination, count(*) AS n FROM reconciliation_records r JOIN executions e ON e.id=r.execution_id
              WHERE r.tenant_id=:t GROUP BY 1, 2"""), dict(t=tenant))).all()
    out = []
    for w in sorted({x.workflow_id for x in states}):
        mine = {x.state: x.n for x in states if x.workflow_id == w}
        out.append({"workflow_id": w, "total": sum(mine.values()), "states": mine,
                    "outcomes": {x.result: x.n for x in outcomes if x.workflow_id == w}, "failures": {x.category: x.n for x in failures if x.workflow_id == w},
                    "assistance": {"zero_touch": sum(x.n for x in helped if x.workflow_id == w and not x.approved),
                                   "approval_assisted": sum(x.n for x in helped if x.workflow_id == w and x.approved)},
                    "reconciliations": {x.determination: x.n for x in determinations if x.workflow_id == w},
                    "duration_s": next(({"mean": x.mean_s, "p50": x.p50_s, "p95": x.p95_s} for x in timing if x.workflow_id == w), None)})
    return {"workflows": out}
