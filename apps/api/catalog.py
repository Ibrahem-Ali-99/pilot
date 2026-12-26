"""Frontend-facing read endpoints (catalog, graph, history, inboxes, statistics)."""
from __future__ import annotations

from collections.abc import Callable
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncEngine

from apps.api.security import require
from pilot.auth.service import Principal
from pilot.observability import catalog as C

Limit = Query(50, ge=1, le=100)
Offset = Query(0, ge=0, le=1_000_000)


def build_router(engine: Callable[[], AsyncEngine]) -> APIRouter:
    r = APIRouter()

    @r.get("/v1/catalog/workflows")
    async def workflows(me: Principal = Depends(require("workflow.read"))):
        return await C.workflows(engine(), me.tenant_id)

    @r.get("/v1/catalog/workflows/{workflow_id}/versions/{version}/graph")
    async def graph(workflow_id: str, version: int, me: Principal = Depends(require("workflow.read"))):
        out = await C.graph(engine(), me.tenant_id, workflow_id, version)
        if out is None: raise HTTPException(404, "workflow version not found")
        return out

    @r.get("/v1/history")
    async def history(workflow_id: Optional[str] = None, state: Optional[str] = None, business_key: Optional[str] = None, limit: int = Limit, offset: int = Offset,
                      me: Principal = Depends(require("execution.read"))):
        return await C.history(engine(), me.tenant_id, workflow_id=workflow_id, state=state, business_key=business_key, limit=limit, offset=offset)

    @r.get("/v1/inbox/approvals")
    async def approval_inbox(status: Optional[str] = "PENDING", limit: int = Limit, offset: int = Offset, me: Principal = Depends(require("approval.read"))):
        return await C.approval_inbox(engine(), me.tenant_id, status=status, limit=limit, offset=offset)

    @r.get("/v1/inbox/exceptions")
    async def exception_inbox(status: Optional[str] = "OPEN", limit: int = Limit, offset: int = Offset, me: Principal = Depends(require("exception.read"))):
        return await C.exception_inbox(engine(), me.tenant_id, status=status, limit=limit, offset=offset)

    @r.get("/v1/statistics")
    async def statistics(me: Principal = Depends(require("execution.read"))):
        return await C.statistics(engine(), me.tenant_id)

    return r
