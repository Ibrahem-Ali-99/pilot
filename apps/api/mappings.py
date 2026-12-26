"""Endpoints for operator-guided recovery. Reading, proposing and deciding are separate permissions."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from apps.api.security import require
from pilot.mappings import registry


class Propose(BaseModel):
    model_config = ConfigDict(extra="forbid")
    candidate: int = Field(ge=0, le=200)


class Decide(BaseModel):
    model_config = ConfigDict(extra="forbid")
    supersede: bool = False


def build_router(engine) -> APIRouter:
    router = APIRouter()

    async def call(coro):
        try: return await coro
        except registry.MappingError as e: raise HTTPException(e.status, e.detail) from None

    @router.get("/v1/mapping-requests")
    async def requests(status: Optional[str] = None, me=Depends(require("mapping.read"))): return await registry.list_requests(engine(), me.tenant_id, status)

    @router.get("/v1/mapping-requests/{request_id}")
    async def request(request_id: str, me=Depends(require("mapping.read"))):
        async with engine().connect() as c: return await call(registry.get_request(c, me.tenant_id, request_id))

    @router.post("/v1/mapping-requests/{request_id}/propose", status_code=201)
    async def propose(request_id: str, body: Propose, me=Depends(require("mapping.propose"))): return await call(registry.propose(engine(), me.tenant_id, me.name, request_id, body.candidate))

    @router.post("/v1/mapping-requests/{request_id}/reject")
    async def reject_request(request_id: str, me=Depends(require("mapping.decide"))): return await call(registry.reject_request(engine(), me.tenant_id, me.name, request_id))

    @router.get("/v1/mappings")
    async def mappings(status: Optional[str] = None, me=Depends(require("mapping.read"))): return await registry.list_mappings(engine(), me.tenant_id, status)

    @router.get("/v1/mappings/{mapping_id}")
    async def mapping(mapping_id: str, me=Depends(require("mapping.read"))):
        async with engine().connect() as c: return await call(registry.get_mapping(c, me.tenant_id, mapping_id))

    @router.get("/v1/mappings/{mapping_id}/history")
    async def mapping_history(mapping_id: str, me=Depends(require("mapping.read"))): return await call(registry.history(engine(), me.tenant_id, mapping_id))

    @router.post("/v1/mappings/{mapping_id}/confirm")
    async def confirm(mapping_id: str, body: Decide, me=Depends(require("mapping.decide"))): return await call(registry.confirm(engine(), me.tenant_id, me.name, mapping_id, supersede=body.supersede))

    @router.post("/v1/mappings/{mapping_id}/reject")
    async def reject(mapping_id: str, me=Depends(require("mapping.decide"))): return await call(registry.reject(engine(), me.tenant_id, me.name, mapping_id))

    @router.post("/v1/mappings/{mapping_id}/revoke")
    async def revoke(mapping_id: str, me=Depends(require("mapping.decide"))): return await call(registry.revoke(engine(), me.tenant_id, me.name, mapping_id))

    return router
