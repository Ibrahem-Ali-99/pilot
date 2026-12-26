"""Authentication dependency, permission guard and identity administration endpoints. Tenant always comes from the credential."""
from __future__ import annotations

import asyncio
import secrets
import uuid
from collections.abc import Callable
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from pilot.auth import passwords, service
from pilot.auth.service import AuthError, Principal

Role = Literal["administrator", "designer", "operator", "approver", "auditor", "integration"]
_engine: dict[str, Callable[[], AsyncEngine]] = {}


async def principal(authorization: Optional[str] = Header(None)) -> Principal:
    if not authorization or not authorization.startswith("Bearer "): raise HTTPException(401, "missing bearer credential")
    try: return await service.authenticate(_engine["get"](), authorization[7:])
    except AuthError as e: raise HTTPException(e.status, e.detail) from None


def require(permission: str) -> Callable[..., Any]:
    async def guard(me: Principal = Depends(principal)) -> Principal:
        if not me.can(permission):
            async with _engine["get"]().begin() as c:
                await service.audit(c, me.tenant_id, me.ref, "authz.denied", "permission", permission)
            raise HTTPException(403, f"permission {permission} required")
        return me
    return guard


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(_In):
    tenant: str = Field(max_length=40)
    username: str = Field(max_length=48)
    password: str = Field(max_length=passwords.MAX_LENGTH)


class NewUser(_In):
    username: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,47}$")
    password: str = Field(min_length=passwords.MIN_LENGTH, max_length=passwords.MAX_LENGTH)
    roles: list[Role]
    display_name: Optional[str] = Field(default=None, min_length=1, max_length=80, pattern=r"^[\w .,'-]+$")


class UserChange(_In):
    roles: Optional[list[Role]] = None
    disabled: Optional[bool] = None


class PasswordChange(_In):
    current: str = Field(max_length=passwords.MAX_LENGTH)
    new: str = Field(min_length=passwords.MIN_LENGTH, max_length=passwords.MAX_LENGTH)


class NewKey(_In):
    name: str = Field(pattern=r"^[a-z][a-z0-9_.-]{1,47}$")
    roles: list[Literal["operator", "designer", "auditor", "integration"]] = Field(min_length=1)
    ttl_days: int = Field(default=30, ge=1, le=365)


def build_router(engine_getter: Callable[[], AsyncEngine]) -> APIRouter:
    _engine["get"] = engine_getter
    r = APIRouter()

    @r.post("/v1/auth/login")
    async def login(body: Login, request: Request):
        try: return await service.login(engine_getter(), body.tenant, body.username, body.password, request.client.host if request.client else "?")
        except AuthError as e: raise HTTPException(e.status, e.detail) from None

    @r.post("/v1/auth/logout")
    async def logout(me: Principal = Depends(principal)):
        if me.session_id:
            async with engine_getter().begin() as c:
                await c.execute(text("UPDATE sessions SET revoked_at=now() WHERE id=CAST(:i AS uuid)"), dict(i=me.session_id))
                await service.audit(c, me.tenant_id, me.ref, "auth.logout", "sessions", me.session_id)
        return {"ok": True}

    @r.get("/v1/auth/me")
    async def whoami(me: Principal = Depends(principal)):
        return {"tenant_id": me.tenant_id, "name": me.name, "display_name": me.display_name or me.name, "kind": me.kind, "roles": list(me.roles), "permissions": sorted(me.permissions)}

    @r.post("/v1/auth/password")
    async def change_password(body: PasswordChange, me: Principal = Depends(principal)):
        if me.kind != "user": raise HTTPException(403, "only users have passwords")
        async with engine_getter().connect() as c:
            stored: str = (await c.execute(text("SELECT password_hash FROM users WHERE id=CAST(:i AS uuid)"), dict(i=me.id))).scalar_one()
        if not await asyncio.to_thread(passwords.verify, body.current, stored): raise HTTPException(401, "invalid credentials")
        new = await asyncio.to_thread(passwords.hash_password, body.new)
        async with engine_getter().begin() as c:
            await c.execute(text("UPDATE users SET password_hash=:p WHERE id=CAST(:i AS uuid)"), dict(p=new, i=me.id))
            await service.revoke_sessions(c, me.tenant_id, me.id)          # every session, including this one
            await service.audit(c, me.tenant_id, me.ref, "auth.password_changed", "users", me.id)
        return {"ok": True}

    @r.get("/v1/users")
    async def users(me: Principal = Depends(require("user.manage"))):
        async with engine_getter().connect() as c:
            rows = (await c.execute(text("SELECT id::text, username, display_name, roles, disabled_at::text, created_at::text FROM users WHERE tenant_id=:t ORDER BY username"), dict(t=me.tenant_id))).all()
        return [dict(x._mapping) for x in rows]

    @r.post("/v1/users", status_code=201)
    async def new_user(body: NewUser, me: Principal = Depends(require("user.manage"))):
        try: uid = await service.create_user(engine_getter(), me.tenant_id, body.username, body.password, list(body.roles), actor=me.ref, display_name=body.display_name)
        except IntegrityError: raise HTTPException(409, "username already exists") from None
        return {"id": uid}

    @r.patch("/v1/users/{user_id}")
    async def change_user(user_id: str, body: UserChange, me: Principal = Depends(require("user.manage"))):
        uid = _uuid(user_id)
        if uid == me.id: raise HTTPException(403, "you may not change your own roles or status")
        async with engine_getter().begin() as c:
            await service.set_actor(c, me.ref)
            row = (await c.execute(text("""UPDATE users SET roles = COALESCE(CAST(:r AS text[]), roles),
                  disabled_at = CASE WHEN CAST(:d AS boolean) IS NULL THEN disabled_at WHEN CAST(:d AS boolean) THEN now() ELSE NULL END
                  WHERE id=CAST(:i AS uuid) AND tenant_id=:t RETURNING id"""), dict(r=None if body.roles is None else list(body.roles), d=body.disabled, i=uid, t=me.tenant_id))).first()
            if not row: raise HTTPException(404, "user not found")
            await service.revoke_sessions(c, me.tenant_id, uid)            # a role change takes effect through a new login
        return {"ok": True}

    @r.post("/v1/service-keys", status_code=201)
    async def new_key(body: NewKey, me: Principal = Depends(require("user.manage"))):
        key = "pk_" + secrets.token_urlsafe(32)
        try:
            async with engine_getter().begin() as c:
                kid: str = (await c.execute(text("""INSERT INTO api_identities (tenant_id, name, key_sha256, roles, expires_at)
                      VALUES (:t,:n,:h,CAST(:r AS text[]), now() + make_interval(days => :d)) RETURNING id::text"""),
                      dict(t=me.tenant_id, n=body.name, h=service.token_digest(key), r=list(body.roles), d=body.ttl_days))).scalar_one()
                await service.audit(c, me.tenant_id, me.ref, "service_key.issued", "api_identities", kid, {"roles": list(body.roles), "ttl_days": body.ttl_days})
        except IntegrityError: raise HTTPException(409, "a key with this name already exists") from None
        return {"id": kid, "key": key, "shown_once": True}

    @r.delete("/v1/service-keys/{key_id}")
    async def revoke_key(key_id: str, me: Principal = Depends(require("user.manage"))):
        kid = _uuid(key_id)
        async with engine_getter().begin() as c:
            row = (await c.execute(text("UPDATE api_identities SET revoked_at=now() WHERE id=CAST(:i AS uuid) AND tenant_id=:t AND revoked_at IS NULL RETURNING id"), dict(i=kid, t=me.tenant_id))).first()
            if not row: raise HTTPException(404, "key not found")
            await service.audit(c, me.tenant_id, me.ref, "service_key.revoked", "api_identities", kid)
        return {"ok": True}

    return r


def _uuid(value: str) -> str:
    try: return str(uuid.UUID(value))
    except ValueError: raise HTTPException(404, "not found") from None
