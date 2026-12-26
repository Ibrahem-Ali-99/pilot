"""Tenant-scoped connection management and the run-time gate every connector step passes through.

A connection binds a tenant to ONE connector version, ONE approved origin, a method subset and credential REFERENCES (never values).
Every change bumps the version. An execution is pinned to the version it first used; a disabled or changed connection stops it before the next call."""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from pilot.connectors.registry import ConnectorError, config_errors, get, step_errors
from pilot.core.errors import ErrorCategory as EC, PilotError
from pilot.integrations.http import ConnectionInfo
from pilot.workflows.models import ApiRequestStep, BrowserSessionStep, DocumentCheckStep, OpLogin

COLUMNS = "name, kind, connector, base_origin, allowed_methods, secret_refs, status, version"


class ConfigRejected(Exception):
    pass


async def _policy(c: AsyncConnection, tenant_id: str) -> tuple[set[str], set[str]]:
    origins = {r[0] for r in await c.execute(text("SELECT origin FROM approved_origins WHERE tenant_id=:t"), dict(t=tenant_id))}
    grants = {r[0] for r in await c.execute(text("SELECT name FROM secret_grants WHERE tenant_id=:t AND revoked_at IS NULL"), dict(t=tenant_id))}
    return origins, grants


async def _validate(c: AsyncConnection, tenant_id: str, connector: str, base_origin: str, allowed_methods: list[str], secret_refs: dict) -> str:
    try: definition = get(connector)
    except ConnectorError as e: raise ConfigRejected(str(e)) from e
    origins, grants = await _policy(c, tenant_id)
    errors = config_errors(definition, base_origin=base_origin, allowed_methods=allowed_methods, secret_refs=secret_refs, allowed_origins=origins, secret_grants=grants)
    if errors: raise ConfigRejected("; ".join(errors))
    return definition.kind


async def _event(c: AsyncConnection, tenant_id: str, name: str, version: int, event: str, actor: str, details: dict | None = None) -> None:
    await c.execute(text("INSERT INTO connection_events (tenant_id,connection,version,event,actor,details) VALUES (:t,:n,:v,:e,:a,CAST(:d AS jsonb))"),
                    dict(t=tenant_id, n=name, v=version, e=event, a=actor, d=json.dumps(details or {})))


async def create(engine: AsyncEngine, tenant_id: str, name: str, *, connector: str, base_origin: str, allowed_methods: list[str], secret_refs: dict, actor: str) -> dict:
    async with engine.begin() as c:
        kind = await _validate(c, tenant_id, connector, base_origin, allowed_methods, secret_refs)
        row = (await c.execute(text(f"""INSERT INTO connections (tenant_id,name,kind,connector,base_origin,allowed_methods,secret_refs)
              VALUES (:t,:n,:k,:c,:o,:m,CAST(:s AS jsonb)) ON CONFLICT (tenant_id,name) DO NOTHING RETURNING {COLUMNS}"""),
                               dict(t=tenant_id, n=name, k=kind, c=connector, o=base_origin, m=allowed_methods, s=json.dumps(secret_refs)))).first()
        if not row: raise ConfigRejected(f"connection {name!r} already exists")
        await _event(c, tenant_id, name, 1, "CREATED", actor, {"connector": connector, "origin": base_origin})
    return dict(row._mapping)


async def update(engine: AsyncEngine, tenant_id: str, name: str, *, base_origin: str, allowed_methods: list[str], secret_refs: dict, actor: str) -> dict | None:
    async with engine.begin() as c:
        cur = (await c.execute(text("SELECT connector FROM connections WHERE tenant_id=:t AND name=:n"), dict(t=tenant_id, n=name))).first()
        if not cur: return None
        await _validate(c, tenant_id, cur.connector, base_origin, allowed_methods, secret_refs)
        row = (await c.execute(text(f"UPDATE connections SET base_origin=:o, allowed_methods=:m, secret_refs=CAST(:s AS jsonb), version=version+1, updated_at=now() WHERE tenant_id=:t AND name=:n RETURNING {COLUMNS}"),
                               dict(t=tenant_id, n=name, o=base_origin, m=allowed_methods, s=json.dumps(secret_refs)))).one()
        await _event(c, tenant_id, name, row.version, "UPDATED", actor, {"origin": base_origin})
    return dict(row._mapping)


async def set_status(engine: AsyncEngine, tenant_id: str, name: str, status: str, *, actor: str) -> dict | None:
    async with engine.begin() as c:
        row = (await c.execute(text(f"UPDATE connections SET status=:s, version=version+1, updated_at=now() WHERE tenant_id=:t AND name=:n RETURNING {COLUMNS}"), dict(t=tenant_id, n=name, s=status))).first()
        if not row: return None
        await _event(c, tenant_id, name, row.version, "DISABLED" if status == "disabled" else "ENABLED", actor)
    return dict(row._mapping)


async def list_all(engine: AsyncEngine, tenant_id: str) -> list[dict]:
    async with engine.connect() as c:
        return [dict(r._mapping) for r in await c.execute(text(f"SELECT {COLUMNS} FROM connections WHERE tenant_id=:t ORDER BY name"), dict(t=tenant_id))]


async def request_check(engine: AsyncEngine, tenant_id: str, name: str, *, actor: str) -> str | None:
    """Queue a connectivity test. Only the worker can reach connected applications, so the worker performs it."""
    async with engine.begin() as c:
        row = (await c.execute(text("SELECT version FROM connections WHERE tenant_id=:t AND name=:n"), dict(t=tenant_id, n=name))).first()
        if not row: return None
        check: str = (await c.execute(text("INSERT INTO connection_checks (tenant_id,connection,version,requested_by) VALUES (:t,:n,:v,:a) RETURNING id::text"),
                                      dict(t=tenant_id, n=name, v=row.version, a=actor))).scalar_one()
        await _event(c, tenant_id, name, row.version, "TEST_REQUESTED", actor)
    return check


async def checks(engine: AsyncEngine, tenant_id: str, name: str) -> list[dict]:
    async with engine.connect() as c:
        return [dict(r._mapping) for r in await c.execute(text("""SELECT id::text, version, status, diagnostic, requested_by, created_at::text, finished_at::text FROM connection_checks
              WHERE tenant_id=:t AND connection=:n ORDER BY created_at DESC LIMIT 20"""), dict(t=tenant_id, n=name))]


async def run_pending_checks(engine: AsyncEngine, client: Any) -> int:
    """Worker side: unauthenticated GET of the connector's health path on the approved origin. Diagnostics carry a status or error class only."""
    async with engine.connect() as c:
        pending = (await c.execute(text("SELECT id::text, tenant_id, connection FROM connection_checks WHERE status='PENDING' ORDER BY created_at LIMIT 5"))).all()
    for p in pending:
        try:
            conn = await info(engine, p.tenant_id, p.connection)
            resp = await client.get(conn.base_origin + get(conn.connector).health_path, timeout=5)
            status, note = ("OK" if resp.status_code == 200 else "FAILED"), f"http {resp.status_code}"
        except PilotError as e: status, note = "FAILED", e.message[:160]
        except Exception as e: status, note = "FAILED", type(e).__name__
        async with engine.begin() as c:
            await c.execute(text("UPDATE connection_checks SET status=:s, diagnostic=:d, finished_at=now() WHERE id=CAST(:i AS uuid) AND status='PENDING'"), dict(s=status, d=note, i=p.id))
    return len(pending)


async def info(engine: AsyncEngine, tenant_id: str, name: str) -> ConnectionInfo:
    """Current, usable connection of THIS tenant; anything else is blocked."""
    async with engine.connect() as c:
        r = (await c.execute(text(f"SELECT {COLUMNS} FROM connections WHERE tenant_id=:t AND name=:n"), dict(t=tenant_id, n=name))).first()
        if not r: raise PilotError(EC.POLICY_BLOCKED, f"connection {name!r} does not exist for this tenant")
        if r.status != "active": raise PilotError(EC.POLICY_BLOCKED, f"connection {name!r} is disabled")
        origins, grants = await _policy(c, tenant_id)
    if r.base_origin not in origins: raise PilotError(EC.POLICY_BLOCKED, f"connection {name!r}: destination is not approved")
    if not set(r.secret_refs.values()) <= grants: raise PilotError(EC.POLICY_BLOCKED, f"connection {name!r}: credential reference is not granted")
    return ConnectionInfo(r.name, r.kind, r.base_origin, tuple(r.allowed_methods), r.secret_refs, r.connector, r.version)


async def for_step(engine: AsyncEngine, tenant_id: str, execution_id: str, step: ApiRequestStep | BrowserSessionStep | DocumentCheckStep) -> ConnectionInfo:
    """Run-time gate, evaluated before EVERY connector call (including reconciliation reads): active, approved, unchanged since first use, step inside the connector."""
    conn = await info(engine, tenant_id, step.connection)
    try: connector = get(conn.connector)
    except ConnectorError as e: raise PilotError(EC.POLICY_BLOCKED, f"connection {conn.name!r}: {e}") from e
    problems: list[Any] = step_errors(connector, step)
    if isinstance(step, BrowserSessionStep):
        used = {n for a in step.actions if isinstance(a, OpLogin) for n in (a.username_secret, a.password_secret)}
        if not used <= set(conn.secret_refs.values()): problems.append("step uses a credential that does not belong to this connection")
    if problems: raise PilotError(EC.POLICY_BLOCKED, "; ".join(problems))
    async with engine.begin() as c:
        pinned: int = (await c.execute(text("""UPDATE executions SET connection_pins = CASE WHEN connection_pins ? :n THEN connection_pins ELSE connection_pins || jsonb_build_object(CAST(:n AS text), CAST(:v AS int)) END
              WHERE id=CAST(:e AS uuid) AND tenant_id=:t RETURNING (connection_pins->>:n)::int"""), dict(n=conn.name, v=conn.version, e=execution_id, t=tenant_id))).scalar_one()
    if pinned != conn.version: raise PilotError(EC.POLICY_BLOCKED, f"connection {conn.name!r} changed during this execution (version {pinned} -> {conn.version})")
    return conn
