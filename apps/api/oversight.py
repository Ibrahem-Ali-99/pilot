"""Approval inbox and decisions, approval policies, exception inbox, audit history, secret-grant revocation. All tenant-scoped."""
from __future__ import annotations

import json
from collections.abc import Callable
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from apps.api.security import require
from pilot.approvals import service as A
from pilot.auth.service import Principal, audit, set_actor
from pilot.exceptions import service as X
from pilot.execution.coordinator import Coordinator
from pilot.workflows.models import Condition


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Decision(_In):
    reason: str = Field(default="", max_length=300)


class Rule(_In):
    when: Optional[Condition] = None                # absent => always require
    bind: list[str] = Field(default_factory=list, max_length=20)
    requires_distinct: bool = False
    ttl_s: int = Field(default=A.DEFAULT_TTL_S, ge=1, le=A.MAX_TTL_S)
    risk: Literal["standard", "high"] = "standard"


class Policy(_In):
    name: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,60}$")
    workflow_id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,47}$")
    step_id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,47}$")
    enabled: bool = True
    rule: Rule = Field(default_factory=Rule)


class Resolve(_In):
    action: Literal["recheck", "resume", "reject", "escalate", "cancel"]
    note: str = Field(default="", max_length=300)


def build_router(engine: Callable[[], AsyncEngine], co: Callable[[], Coordinator]) -> APIRouter:
    r = APIRouter()

    async def call(coro):
        try: return await coro
        except (A.ApprovalError, X.ExceptionError) as e: raise HTTPException(e.status, e.detail) from None

    # ---- approvals
    @r.get("/v1/approvals")
    async def approvals(status: Optional[str] = None, me: Principal = Depends(require("approval.read"))):
        return await A.list_all(engine(), me.tenant_id, status)

    @r.get("/v1/approvals/{approval_id}")
    async def approval(approval_id: str, me: Principal = Depends(require("approval.read"))):
        return await call(A.get(engine(), me.tenant_id, approval_id))

    @r.get("/v1/approvals/{approval_id}/documents/{sha256}")
    async def approval_document(approval_id: str, sha256: str, me: Principal = Depends(require("approval.read"))):
        if not (me.can("approval.decide") or me.can("audit.read")): raise HTTPException(403, "only approvers and auditors open documents")
        data = await call(A.document(engine(), me.tenant_id, approval_id, sha256))
        return Response(data, media_type="application/octet-stream",            # never rendered by the browser from this origin
                        headers={"Content-Disposition": f'attachment; filename="{sha256[:12]}.bin"', "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})

    @r.post("/v1/approvals/{approval_id}/approve")
    async def approve(approval_id: str, body: Decision, me: Principal = Depends(require("approval.decide"))):
        return {"status": await call(A.decide(engine(), me, approval_id, approve=True, reason=body.reason))}

    @r.post("/v1/approvals/{approval_id}/reject")
    async def reject(approval_id: str, body: Decision, me: Principal = Depends(require("approval.decide"))):
        return {"status": await call(A.decide(engine(), me, approval_id, approve=False, reason=body.reason))}

    @r.post("/v1/approvals/{approval_id}/revoke")
    async def revoke(approval_id: str, body: Decision, me: Principal = Depends(require("approval.decide"))):
        return {"status": await call(A.revoke(engine(), me, approval_id, body.reason))}

    # ---- policies
    @r.get("/v1/approval-policies")
    async def policies(me: Principal = Depends(require("policy.read"))):
        async with engine().connect() as c:
            rows = (await c.execute(text("SELECT id::text, name, workflow_id, step_id, version, enabled, rule, updated_by, updated_at::text FROM approval_policies WHERE tenant_id=:t ORDER BY name"), dict(t=me.tenant_id))).all()
        return [dict(x._mapping) for x in rows]

    @r.put("/v1/approval-policies/{name}")
    async def put_policy(name: str, body: Policy, me: Principal = Depends(require("policy.manage"))):
        if name != body.name: raise HTTPException(422, "name in path and body differ")
        rule = json.dumps(body.rule.model_dump(mode="json", by_alias=True, exclude_none=True))
        try:
            async with engine().begin() as c:
                await set_actor(c, me.ref)
                row = (await c.execute(text("""INSERT INTO approval_policies (tenant_id, name, workflow_id, step_id, enabled, rule, updated_by)
                      VALUES (:t,:n,:w,:s,:en,CAST(:r AS jsonb),:by)
                      ON CONFLICT (tenant_id, name) DO UPDATE SET rule=EXCLUDED.rule, enabled=EXCLUDED.enabled, updated_by=EXCLUDED.updated_by, version=approval_policies.version+1, updated_at=now()
                      RETURNING id::text, version, workflow_id, step_id"""), dict(t=me.tenant_id, n=name, w=body.workflow_id, s=body.step_id, en=body.enabled, r=rule, by=me.ref))).one()
                if (row.workflow_id, row.step_id) != (body.workflow_id, body.step_id): raise HTTPException(409, "a policy cannot be moved to another step")
        except IntegrityError: raise HTTPException(409, "policy conflict") from None
        return {"id": row.id, "version": row.version}

    # ---- exceptions
    @r.get("/v1/exceptions")
    async def exceptions(status: Optional[str] = None, me: Principal = Depends(require("exception.read"))):
        return await X.list_all(engine(), me.tenant_id, status)

    @r.get("/v1/exceptions/{exception_id}")
    async def exception(exception_id: str, me: Principal = Depends(require("exception.read"))):
        return await call(X.get(engine(), me.tenant_id, exception_id))

    @r.post("/v1/exceptions/{exception_id}/actions")
    async def resolve(exception_id: str, body: Resolve, me: Principal = Depends(require("exception.resolve"))):
        return await call(X.act(engine(), co(), me, exception_id, body.action, body.note))

    # ---- audit
    @r.get("/v1/audit")
    async def audit_history(after_id: int = 0, action: Optional[str] = None, limit: int = Query(100, ge=1, le=500), me: Principal = Depends(require("audit.read"))):
        async with engine().connect() as c:
            rows = (await c.execute(text("""SELECT id, created_at::text, actor, action, resource_type, resource_id, details, db_role FROM audit_events
                  WHERE tenant_id=:t AND id>:a AND (CAST(:x AS text) IS NULL OR action=:x) ORDER BY id LIMIT :l"""), dict(t=me.tenant_id, a=after_id, x=action, l=limit))).all()
        return [dict(x._mapping) for x in rows]

    # ---- credential revocation (granting stays an owner-only operation)
    @r.post("/v1/secrets/{name}/revoke")
    async def revoke_secret(name: str, me: Principal = Depends(require("connection.manage"))):
        async with engine().begin() as c:
            row = (await c.execute(text("UPDATE secret_grants SET revoked_at=now() WHERE tenant_id=:t AND name=:n AND revoked_at IS NULL RETURNING name"), dict(t=me.tenant_id, n=name))).first()
            if not row: raise HTTPException(404, "active grant not found")
            await audit(c, me.tenant_id, me.ref, "secret.grant_revoked", "secret_grants", name)
        return {"ok": True}

    return r
