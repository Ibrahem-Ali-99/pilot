from __future__ import annotations


from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from pilot.connectors.registry import REGISTRY, step_errors
from pilot.workflows.models import ApiRequestStep, BrowserSessionStep, WorkflowDefinition
from pilot.workflows.validate import Issue, WorkflowInvalid, validate_definition


async def connector_issues(c: AsyncConnection, tenant_id: str, defn: WorkflowDefinition) -> list[Issue]:
    """A step must stay inside the connector its tenant connection is bound to (checked here and again before every call)."""
    bound = {r.name: r.connector for r in await c.execute(text("SELECT name, connector FROM connections WHERE tenant_id=:t"), dict(t=tenant_id))}
    return [Issue("CONNECTOR_VIOLATION", msg, s.id) for s in defn.steps if isinstance(s, (ApiRequestStep, BrowserSessionStep))
            and bound.get(s.connection) in REGISTRY for msg in step_errors(REGISTRY[bound[s.connection]], s)]


async def tenant_connections(engine: AsyncEngine, tenant_id: str) -> set[str]:
    async with engine.connect() as c:
        return {r.name for r in (await c.execute(text("SELECT name FROM connections WHERE tenant_id=:t"), dict(t=tenant_id))).all()}


async def register_version(engine: AsyncEngine, tenant_id: str, defn: WorkflowDefinition) -> dict:
    """Validates (including connection authorization for THIS tenant) and stores a draft version."""
    issues = validate_definition(defn, await tenant_connections(engine, tenant_id))
    if issues: raise WorkflowInvalid(issues)
    async with engine.begin() as c:
        if violations := await connector_issues(c, tenant_id, defn): raise WorkflowInvalid(violations)
        await c.execute(text("INSERT INTO workflow_definitions (tenant_id, workflow_id) VALUES (:t,:w) ON CONFLICT DO NOTHING"), dict(t=tenant_id, w=defn.workflow_id))
        # serialise version numbering without a row lock (FOR UPDATE would need an UPDATE grant the API role deliberately lacks)
        await c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), dict(k=f"wf:{tenant_id}:{defn.workflow_id}"))
        n: int = (await c.execute(text("SELECT COALESCE(max(version),0)+1 FROM workflow_versions WHERE tenant_id=:t AND workflow_id=:w"), dict(t=tenant_id, w=defn.workflow_id))).scalar_one()
        r: str = (await c.execute(text("""INSERT INTO workflow_versions (tenant_id,workflow_id,version,status,definition,content_hash)
              VALUES (:t,:w,:v,'draft',CAST(:d AS jsonb),:h) RETURNING id::text"""), dict(t=tenant_id, w=defn.workflow_id, v=n, d=defn.canonical_json(), h=defn.content_hash()))).scalar_one()
    return {"id": r, "workflow_id": defn.workflow_id, "version": n, "status": "draft", "content_hash": defn.content_hash()}


async def publish_version(engine: AsyncEngine, tenant_id: str, workflow_id: str, version: int) -> dict | None:
    async with engine.begin() as c:
        row = (await c.execute(text("SELECT id::text, status, definition, content_hash FROM workflow_versions WHERE tenant_id=:t AND workflow_id=:w AND version=:v FOR UPDATE"),
                               dict(t=tenant_id, w=workflow_id, v=version))).first()
        if not row: return None
        if row.status == "published": return {"id": row.id, "status": "published", "already": True}
        # re-validate at publish time against the tenant's current connections
        defn = WorkflowDefinition.model_validate(row.definition)
        issues = validate_definition(defn, {r.name for r in (await c.execute(text("SELECT name FROM connections WHERE tenant_id=:t"), dict(t=tenant_id))).all()})
        issues += await connector_issues(c, tenant_id, defn)
        if issues: raise WorkflowInvalid(issues)
        await c.execute(text("UPDATE workflow_versions SET status='published', published_at=now() WHERE id=:i"), dict(i=row.id))
    return {"id": row.id, "status": "published", "already": False}


async def get_published(engine: AsyncEngine, tenant_id: str, workflow_id: str, version: int | None = None) -> dict | None:
    q = "SELECT id::text, version, definition FROM workflow_versions WHERE tenant_id=:t AND workflow_id=:w AND status='published' " + ("AND version=:v" if version else "ORDER BY version DESC LIMIT 1")
    async with engine.connect() as c:
        r = (await c.execute(text(q), dict(t=tenant_id, w=workflow_id, **({"v": version} if version else {})))).first()
    return dict(r._mapping) if r else None
