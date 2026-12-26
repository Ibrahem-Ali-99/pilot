"""Tenant-scoped triggers on PostgreSQL (no broker). Every firing goes through one locked path, so duplicates, concurrent schedulers and restarts
converge on the same execution: idempotency key = trg:<trigger>:<event id>."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import UTC, datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from pilot.execution.coordinator import Coordinator
from pilot.triggers.schedule import Schedule, due_action, next_run
from pilot.workflows.conditions import resolve
from pilot.workflows.models import WorkflowDefinition, fingerprint, validate_input
from pilot.workflows.store import get_published

log = logging.getLogger("pilot.triggers")
EVENT_ID = re.compile(r"^[A-Za-z0-9._:\-]{1,64}$")
COLS = "id::text, tenant_id, name, kind, workflow_id, workflow_version, version, enabled, config, next_run_at, anchor_at"
MAX_DISPATCH_FAILURES = 5
_slots = asyncio.Semaphore(3)            # each firing holds two pooled connections; bound them so the pool cannot deadlock
_failures: dict[str, int] = {}


class TriggerError(Exception):
    pass


class EventConflict(TriggerError):
    pass


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input: Optional[dict[str, Any]] = None
    overlap: Literal["skip", "queue"] = "skip"
    missed: Literal["skip", "run_once"] = "skip"
    secret_ref: Optional[str] = Field(default=None, pattern=r"^WEBHOOK_[A-Z0-9_]{1,32}$")
    interval_s: Optional[int] = None
    daily_at: Optional[str] = None
    timezone: str = "UTC"

    def schedule(self) -> Schedule:
        return Schedule(interval_s=self.interval_s, daily_at=self.daily_at, timezone=self.timezone)


def _config(kind: str, raw: dict) -> Config:
    try:
        cfg = Config(**raw)
        if kind == "schedule": cfg.schedule()
    except ValidationError as e: raise TriggerError(f"invalid trigger configuration: {e.errors()[0]['msg']}") from e
    if kind in ("manual", "schedule") and cfg.input is None: raise TriggerError(f"{kind} trigger needs a fixed input")
    if kind == "webhook" and not cfg.secret_ref: raise TriggerError("webhook trigger needs secret_ref (WEBHOOK_*)")
    if kind != "schedule" and (cfg.interval_s or cfg.daily_at): raise TriggerError(f"{kind} trigger cannot have a schedule")
    return cfg


async def create(engine: AsyncEngine, tenant_id: str, name: str, *, kind: str, workflow_id: str, workflow_version: int | None, config: dict, actor: str) -> dict:
    if kind not in ("manual", "schedule", "webhook"): raise TriggerError("unknown trigger kind")
    cfg = _config(kind, config)
    wf = await get_published(engine, tenant_id, workflow_id, workflow_version)
    if not wf: raise TriggerError("published workflow version not found")
    if cfg.input is not None:
        errors = validate_input(WorkflowDefinition.model_validate(wf["definition"]).input_schema, cfg.input)
        if errors: raise TriggerError("; ".join(errors))
    first = next_run(cfg.schedule(), after=datetime.now(UTC)) if kind == "schedule" else None
    async with engine.begin() as c:
        if cfg.secret_ref and not (await c.execute(text("SELECT 1 FROM secret_grants WHERE tenant_id=:t AND name=:n"), dict(t=tenant_id, n=cfg.secret_ref))).first():
            raise TriggerError("webhook secret is not granted to this tenant")
        row = (await c.execute(text(f"""INSERT INTO triggers (tenant_id,name,kind,workflow_id,workflow_version,config,next_run_at,created_by)
              VALUES (:t,:n,:k,:w,:v,CAST(:c AS jsonb),:x,:a) ON CONFLICT (tenant_id,name) DO NOTHING RETURNING {COLS}"""),
                               dict(t=tenant_id, n=name, k=kind, w=workflow_id, v=workflow_version, c=cfg.model_dump_json(exclude_none=True), x=first, a=actor))).first()
    if not row: raise TriggerError("a trigger with this name already exists")
    return dict(row._mapping)


async def get(engine: AsyncEngine, tenant_id: str, trigger_id: str) -> dict | None:
    async with engine.connect() as c:
        r = (await c.execute(text(f"SELECT {COLS} FROM triggers WHERE tenant_id=:t AND id=CAST(:i AS uuid)"), dict(t=tenant_id, i=trigger_id))).first()
    return dict(r._mapping) if r else None


async def list_all(engine: AsyncEngine, tenant_id: str) -> list[dict]:
    async with engine.connect() as c:
        return [dict(r._mapping) for r in await c.execute(text(f"SELECT {COLS} FROM triggers WHERE tenant_id=:t ORDER BY created_at"), dict(t=tenant_id))]


async def events(engine: AsyncEngine, tenant_id: str, trigger_id: str, limit: int = 100) -> list[dict]:
    async with engine.connect() as c:
        return [dict(r._mapping) for r in await c.execute(text("""SELECT event_id, status, trigger_version, execution_id::text, detail, created_at::text FROM trigger_events
              WHERE tenant_id=:t AND trigger_id=CAST(:i AS uuid) ORDER BY id DESC LIMIT :l"""), dict(t=tenant_id, i=trigger_id, l=limit))]


async def set_enabled(engine: AsyncEngine, tenant_id: str, trigger_id: str, enabled: bool) -> dict | None:
    """Each change is a new trigger version. Re-enabling a schedule starts from now (nothing that was missed while disabled runs)."""
    async with engine.begin() as c:
        row = (await c.execute(text(f"SELECT {COLS} FROM triggers WHERE tenant_id=:t AND id=CAST(:i AS uuid) FOR UPDATE"), dict(t=tenant_id, i=trigger_id))).first()
        if not row: return None
        nxt = next_run(Config(**row.config).schedule(), after=datetime.now(UTC), anchor=row.anchor_at) if row.kind == "schedule" and enabled else row.next_run_at
        new = (await c.execute(text(f"UPDATE triggers SET enabled=:e, version=version+1, next_run_at=:n, updated_at=now() WHERE id=:i RETURNING {COLS}"), dict(e=enabled, n=nxt, i=row.id))).one()
    return dict(new._mapping)


async def _record(c: AsyncConnection, row: Any, event_id: str, status: str, *, execution_id: str | None = None, fp: str = "", detail: str | None = None) -> None:
    await c.execute(text("""INSERT INTO trigger_events (tenant_id,trigger_id,trigger_version,event_id,status,execution_id,payload_fingerprint,detail)
          VALUES (:t,CAST(:i AS uuid),:v,:e,:s,CAST(:x AS uuid),:f,:d) ON CONFLICT (trigger_id,event_id) DO NOTHING"""),
                    dict(t=row.tenant_id, i=row.id, v=row.version, e=event_id, s=status, x=execution_id, f=fp, d=detail))


def _result(status: str, execution_id: str | None = None, *, duplicate: bool = False, detail: str | None = None) -> dict:
    return {"status": status, "execution_id": execution_id, "duplicate": duplicate, "detail": detail}


async def _dispatch(engine: AsyncEngine, c: AsyncConnection, co: Coordinator, row: Any, event_id: str, payload: dict | None, source: str) -> dict:
    """Caller holds the trigger row lock on `c`."""
    cfg = Config(**row.config)
    inp = cfg.input if payload is None else payload
    fp = fingerprint({"input": inp})
    seen = (await c.execute(text("SELECT status, execution_id::text, payload_fingerprint FROM trigger_events WHERE trigger_id=CAST(:i AS uuid) AND event_id=:e"), dict(i=row.id, e=event_id))).first()
    if seen:
        if seen.payload_fingerprint != fp: raise EventConflict("event id already used with a different payload")
        return _result(seen.status, seen.execution_id, duplicate=True)
    wf = await get_published(engine, row.tenant_id, row.workflow_id, row.workflow_version)
    defn = WorkflowDefinition.model_validate(wf["definition"]) if wf else None
    errors = ["published workflow version not found"] if wf is None or defn is None else validate_input(defn.input_schema, inp or {})
    if errors or wf is None or defn is None or inp is None:
        detail = "; ".join(errors)[:200]
        await _record(c, row, event_id, "rejected", fp=fp, detail=detail)
        return _result("rejected", detail=detail)
    if cfg.overlap == "skip" and (await c.execute(text("""SELECT 1 FROM executions WHERE tenant_id=:t AND trigger_id=CAST(:i AS uuid)
              AND state NOT IN ('SUCCEEDED','FAILED','CANCELLED') LIMIT 1"""), dict(t=row.tenant_id, i=row.id))).first():
        await _record(c, row, event_id, "skipped_overlap", fp=fp)
        return _result("skipped_overlap")
    eid, _ = await co.submit(tenant_id=row.tenant_id, workflow_version_id=wf["id"], workflow_id=row.workflow_id, input=inp,
                             input_fingerprint=fingerprint({"wv": wf["id"], "input": inp}), idempotency_key=f"trg:{row.id}:{event_id}",
                             business_key=str(resolve(defn.business_key, {"input": inp})), deadline_s=defn.execution_timeout_s, submitted_by=f"trigger:{row.id}")
    await c.execute(text("UPDATE executions SET trigger_source=:s, trigger_id=CAST(:i AS uuid) WHERE id=CAST(:e AS uuid)"), dict(s=source, i=row.id, e=eid))
    await _record(c, row, event_id, "accepted", execution_id=eid, fp=fp)
    return _result("accepted", eid)


async def fire(engine: AsyncEngine, co: Coordinator, tenant_id: str, trigger_id: str, *, event_id: str, payload: dict | None, source: str) -> dict:
    if not EVENT_ID.match(event_id): raise TriggerError("invalid event id")
    async with _slots, engine.begin() as c:
        row = (await c.execute(text(f"SELECT {COLS} FROM triggers WHERE tenant_id=:t AND id=CAST(:i AS uuid) FOR UPDATE"), dict(t=tenant_id, i=trigger_id))).first()
        if not row: raise TriggerError("trigger not found")
        if not row.enabled: raise TriggerError("trigger is disabled")
        if (source == "webhook") != (row.kind == "webhook") or (source == "schedule"): raise TriggerError(f"a {row.kind} trigger cannot be fired by {source}")
        return await _dispatch(engine, c, co, row, event_id, payload, source)


async def tick(engine: AsyncEngine, co: Coordinator) -> int:
    """Fire or skip every due schedule exactly once, then move it to its next FUTURE occurrence. Safe with any number of schedulers."""
    async with engine.connect() as c:
        ids = [r[0] for r in await c.execute(text("SELECT id::text FROM triggers WHERE enabled AND kind='schedule' AND next_run_at <= now() ORDER BY next_run_at LIMIT 50"))]
    fired = 0
    for tid in ids:
        try:
            async with _slots, engine.begin() as c:
                row = (await c.execute(text(f"SELECT {COLS} FROM triggers WHERE id=CAST(:i AS uuid) AND enabled AND next_run_at <= now() FOR UPDATE SKIP LOCKED"), dict(i=tid))).first()
                if not row: continue                                   # another scheduler has it, or has already moved it on
                cfg, now = Config(**row.config), datetime.now(UTC)
                event_id = f"s{int(row.next_run_at.timestamp())}"
                if _failures.get(tid, 0) >= MAX_DISPATCH_FAILURES:
                    await _record(c, row, event_id, "rejected", detail="dispatch failed repeatedly")
                elif due_action(row.next_run_at, now, cfg.missed) == "fire":
                    fired += (await _dispatch(engine, c, co, row, event_id, None, "schedule"))["status"] == "accepted"
                else:
                    await _record(c, row, event_id, "skipped_missed")
                await c.execute(text("UPDATE triggers SET next_run_at=:n WHERE id=CAST(:i AS uuid)"), dict(n=next_run(cfg.schedule(), after=now, anchor=row.anchor_at), i=tid))
            _failures.pop(tid, None)
        except Exception as e:                                          # transient dispatch problem: the row is unchanged and retried next tick
            _failures[tid] = _failures.get(tid, 0) + 1
            log.warning("trigger dispatch failed: %s", type(e).__name__)
    return fired


async def webhook_target(engine: AsyncEngine, trigger_id: str) -> dict | None:
    """Lookup used before signature verification (the signature, not the URL, authenticates the caller)."""
    async with engine.connect() as c:
        r = (await c.execute(text(f"SELECT {COLS} FROM triggers WHERE id=CAST(:i AS uuid) AND kind='webhook'"), dict(i=trigger_id))).first()
    return dict(r._mapping) if r else None


def parse_webhook_body(body: bytes) -> dict:
    try: data = json.loads(body)
    except ValueError as e: raise TriggerError("body is not JSON") from e
    if not isinstance(data, dict) or set(data) != {"input"} or not isinstance(data["input"], dict): raise TriggerError('body must be {"input": {...}}')
    return data["input"]
