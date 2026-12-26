"""Phase 3 control-plane endpoints: connectors, connections, triggers, webhooks and execution observability. All tenant-scoped."""
from __future__ import annotations

import os
import time
import uuid
from collections.abc import Callable
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncEngine

from apps.api.security import require
from pilot.auth.service import Principal
from pilot.connectors import connections as C
from pilot.connectors.registry import REGISTRY
from pilot.execution.coordinator import Coordinator
from pilot.observability import summary as S
from pilot.triggers import service as T
from pilot.triggers.schedule import verify_signature

NAME = r"^[a-z][a-z0-9_\-]{0,47}$"
MAX_WEBHOOK_BYTES = 16_384


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ConnectionIn(_In):
    base_origin: str = Field(pattern=r"^https?://[^/]+$", max_length=200)
    allowed_methods: list[Literal["GET", "PUT", "POST", "PATCH"]] = Field(min_length=1)
    secret_refs: dict[str, str]


class NewConnection(ConnectionIn):
    name: str = Field(pattern=NAME)
    connector: str = Field(max_length=60)


class NewTrigger(_In):
    name: str = Field(pattern=NAME)
    kind: Literal["manual", "schedule", "webhook"]
    workflow_id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,47}$")
    workflow_version: Optional[int] = Field(default=None, ge=1)
    config: dict[str, Any]


class RunTrigger(_In):
    event_id: str = Field(pattern=r"^[A-Za-z0-9._:\-]{1,64}$")


def _id(value: str, what: str) -> str:
    try: return str(uuid.UUID(value))
    except ValueError: raise HTTPException(404, f"{what} not found") from None


def build_router(engine_getter: Callable[[], AsyncEngine], co_getter: Callable[[], Coordinator]) -> APIRouter:
    r = APIRouter()

    @r.get("/v1/connectors")
    async def connectors(me: Principal = Depends(require("connection.read"))):
        return [c.model_dump(mode="json") for c in REGISTRY.values()]

    @r.get("/v1/connections")
    async def list_connections(me: Principal = Depends(require("connection.read"))):
        return await C.list_all(engine_getter(), me.tenant_id)

    @r.post("/v1/connections", status_code=201)
    async def new_connection(body: NewConnection, me: Principal = Depends(require("connection.manage"))):
        try: return await C.create(engine_getter(), me.tenant_id, body.name, connector=body.connector, base_origin=body.base_origin, allowed_methods=list(body.allowed_methods), secret_refs=body.secret_refs, actor=me.name)
        except C.ConfigRejected as e: raise HTTPException(422, str(e)) from e

    @r.put("/v1/connections/{name}")
    async def change_connection(name: str, body: ConnectionIn, me: Principal = Depends(require("connection.manage"))):
        try: row = await C.update(engine_getter(), me.tenant_id, name, base_origin=body.base_origin, allowed_methods=list(body.allowed_methods), secret_refs=body.secret_refs, actor=me.name)
        except C.ConfigRejected as e: raise HTTPException(422, str(e)) from e
        if row is None: raise HTTPException(404, "connection not found")
        return row

    @r.post("/v1/connections/{name}/{action}")
    async def connection_action(name: str, action: Literal["disable", "enable", "test"], me: Principal = Depends(require("connection.manage"))):
        if action == "test":
            check = await C.request_check(engine_getter(), me.tenant_id, name, actor=me.name)
            if check is None: raise HTTPException(404, "connection not found")
            return {"check_id": check, "status": "PENDING"}
        row = await C.set_status(engine_getter(), me.tenant_id, name, "disabled" if action == "disable" else "active", actor=me.name)
        if row is None: raise HTTPException(404, "connection not found")
        return row

    @r.get("/v1/connections/{name}/checks")
    async def connection_checks(name: str, me: Principal = Depends(require("connection.read"))):
        return await C.checks(engine_getter(), me.tenant_id, name)

    @r.get("/v1/triggers")
    async def list_triggers(me: Principal = Depends(require("trigger.read"))):
        return await T.list_all(engine_getter(), me.tenant_id)

    @r.post("/v1/triggers", status_code=201)
    async def new_trigger(body: NewTrigger, me: Principal = Depends(require("trigger.manage"))):
        try: return await T.create(engine_getter(), me.tenant_id, body.name, kind=body.kind, workflow_id=body.workflow_id, workflow_version=body.workflow_version, config=body.config, actor=me.name)
        except T.TriggerError as e: raise HTTPException(422, str(e)) from e

    @r.post("/v1/triggers/{trigger_id}/{action}")
    async def toggle_trigger(trigger_id: str, action: Literal["enable", "disable"], me: Principal = Depends(require("trigger.manage"))):
        row = await T.set_enabled(engine_getter(), me.tenant_id, _id(trigger_id, "trigger"), action == "enable")
        if row is None: raise HTTPException(404, "trigger not found")
        return row

    @r.post("/v1/manual-triggers/{trigger_id}/run", status_code=202)
    async def run_trigger(trigger_id: str, body: RunTrigger, me: Principal = Depends(require("trigger.manage"))):
        try: return await T.fire(engine_getter(), co_getter(), me.tenant_id, _id(trigger_id, "trigger"), event_id=body.event_id, payload=None, source="manual")
        except T.EventConflict as e: raise HTTPException(409, str(e)) from e
        except T.TriggerError as e: raise HTTPException(409, str(e)) from e

    @r.get("/v1/triggers/{trigger_id}/events")
    async def trigger_events(trigger_id: str, me: Principal = Depends(require("trigger.read"))):
        return await T.events(engine_getter(), me.tenant_id, _id(trigger_id, "trigger"))

    @r.post("/v1/hooks/{trigger_id}", status_code=202)
    async def webhook(trigger_id: str, request: Request):
        """Authenticated by HMAC over timestamp, event id and body; no bearer key. Unknown trigger and bad signature are indistinguishable."""
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_WEBHOOK_BYTES: raise HTTPException(413, "body too large")
        h = request.headers
        event_id, stamp, signature = h.get("x-pilot-event-id", ""), h.get("x-pilot-timestamp", ""), h.get("x-pilot-signature", "")
        row = await T.webhook_target(engine_getter(), _id(trigger_id, "trigger"))
        secret = os.environ.get(f"SECRET_{row['config']['secret_ref']}") if row else None
        if not row or not secret or not T.EVENT_ID.match(event_id) or not verify_signature(secret, stamp, event_id, body, signature, now=time.time()):
            raise HTTPException(401, "invalid signature")
        try: return await T.fire(engine_getter(), co_getter(), row["tenant_id"], row["id"], event_id=event_id, payload=T.parse_webhook_body(body), source="webhook")
        except T.EventConflict as e: raise HTTPException(409, str(e)) from e
        except T.TriggerError as e: raise HTTPException(409, str(e)) from e

    @r.get("/v1/execution-summaries")
    async def summaries(state: Optional[str] = None, workflow_id: Optional[str] = None, limit: int = Query(50, ge=1, le=200), me: Principal = Depends(require("execution.read"))):
        return await S.listing(engine_getter(), me.tenant_id, state=state, workflow_id=workflow_id, limit=limit)

    @r.get("/v1/executions/{eid}/summary")
    async def summary(eid: str, me: Principal = Depends(require("execution.read"))):
        out = await S.detail(engine_getter(), me.tenant_id, _id(eid, "execution"))
        if out is None: raise HTTPException(404, "execution not found")
        return out

    return r
