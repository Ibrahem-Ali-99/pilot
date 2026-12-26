"""Human login with opaque server-side sessions, and expiring / revocable service keys. Only SHA-256 digests of tokens are stored."""
from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from pilot.auth import passwords
from pilot.auth.permissions import HUMAN_ONLY, permissions_for

SESSION_ABSOLUTE_S, SESSION_IDLE_S = 8 * 3600, 30 * 60
LOCK_AFTER, LOCK_BASE_S, LOCK_MAX_S = 5, 60, 900
CLIENT_WINDOW_S, CLIENT_MAX_ATTEMPTS = 60, 60
_DUMMY = passwords.hash_password(secrets.token_urlsafe(24))           # same work for an unknown user
_slots = asyncio.Semaphore(2)                                         # bounds scrypt memory use
_attempts: dict[str, deque] = {}


class AuthError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail); self.status, self.detail = status, detail


@dataclass(frozen=True)
class Principal:
    tenant_id: str
    name: str
    kind: str                       # 'user' | 'key'
    id: str
    roles: tuple[str, ...]
    permissions: frozenset[str] = field(default_factory=frozenset)
    session_id: str | None = None
    display_name: str = ""              # shown to people; `name` stays the sign-in or key name

    @property
    def ref(self) -> str: return f"{self.kind}:{self.id}"

    def can(self, permission: str) -> bool: return permission in self.permissions


def token_digest(token: str) -> str: return hashlib.sha256(token.encode()).hexdigest()


async def audit(c: AsyncConnection, tenant: str, actor: str, action: str, resource_type: str, resource_id: str, details: dict | None = None) -> None:
    await c.execute(text("INSERT INTO audit_events (tenant_id, actor, action, resource_type, resource_id, details) VALUES (:t,:a,:x,:r,:i,CAST(:d AS jsonb))"),
                    dict(t=tenant, a=actor[:120], x=action, r=resource_type, i=resource_id[:120], d=json.dumps(details or {})))


async def set_actor(c: AsyncConnection, actor: str) -> None:
    """Names the actor for the audit triggers, for this transaction only."""
    await c.execute(text("SELECT set_config('pilot.actor', :a, true)"), dict(a=actor[:120]))


async def authenticate(engine: AsyncEngine, token: str) -> Principal:
    h = token_digest(token)
    async with engine.begin() as c:
        s = (await c.execute(text("""UPDATE sessions s SET last_seen_at = now() FROM users u
              WHERE s.token_sha256=:h AND u.id=s.user_id AND s.revoked_at IS NULL AND u.disabled_at IS NULL AND s.expires_at > now()
                AND s.last_seen_at > now() - make_interval(secs => :idle)
              RETURNING s.id::text AS sid, u.id::text AS uid, u.tenant_id, u.username, u.display_name, u.roles"""), dict(h=h, idle=SESSION_IDLE_S))).first()
        if s:
            return Principal(s.tenant_id, s.username, "user", s.uid, tuple(s.roles), frozenset(permissions_for(s.roles)), s.sid, s.display_name or "")
        k = (await c.execute(text("""SELECT id::text, tenant_id, name, roles, can_manage_mappings, can_manage_integrations FROM api_identities
              WHERE key_sha256=:h AND revoked_at IS NULL AND expires_at > now()"""), dict(h=h))).first()
    if not k: raise AuthError(401, "invalid, expired or revoked credential")
    perms = permissions_for(k.roles)
    if k.can_manage_mappings: perms |= {"mapping.read", "mapping.propose", "mapping.decide", "execution.read"}
    if k.can_manage_integrations: perms |= {"connection.read", "connection.manage", "trigger.read", "trigger.manage", "execution.read"}
    return Principal(k.tenant_id, k.name, "key", k.id, tuple(k.roles), frozenset(perms - HUMAN_ONLY))


def throttle_client(client: str) -> None:
    now, q = time.monotonic(), _attempts.setdefault(client, deque())
    while q and now - q[0] > CLIENT_WINDOW_S: q.popleft()
    if len(q) >= CLIENT_MAX_ATTEMPTS: raise AuthError(429, "too many login attempts")
    q.append(now)


async def login(engine: AsyncEngine, tenant: str, username: str, password: str, client: str) -> dict:
    throttle_client(client)
    async with engine.connect() as c:
        u = (await c.execute(text("SELECT id::text, password_hash, disabled_at, locked_until > now() AS locked, failed_logins, roles FROM users WHERE tenant_id=:t AND username=:u"),
                             dict(t=tenant, u=username))).first()
    async with _slots:
        ok = await asyncio.to_thread(passwords.verify, password, u.password_hash if u else _DUMMY)
    refused = AuthError(401, "invalid credentials")           # one message for unknown user, wrong password, locked and disabled
    if u is None: raise refused
    async with engine.begin() as c:
        if not ok or u.locked or u.disabled_at is not None:
            if not ok and not u.locked:
                n = u.failed_logins + 1
                lock = min(LOCK_MAX_S, LOCK_BASE_S * 2 ** (n - LOCK_AFTER)) if n >= LOCK_AFTER else None
                await c.execute(text("UPDATE users SET failed_logins = failed_logins + 1, locked_until = CASE WHEN CAST(:l AS float8) IS NULL THEN locked_until ELSE now() + make_interval(secs => CAST(:l AS float8)) END WHERE id=CAST(:i AS uuid)"),
                                dict(l=lock, i=u.id))
            await audit(c, tenant, f"user:{u.id}", "auth.login_failed", "users", u.id, {"locked": bool(u.locked), "disabled": u.disabled_at is not None})
            failed = True
        else:
            token = secrets.token_urlsafe(32)
            await c.execute(text("UPDATE users SET failed_logins=0, locked_until=NULL WHERE id=CAST(:i AS uuid)"), dict(i=u.id))
            await c.execute(text("INSERT INTO sessions (tenant_id, user_id, token_sha256, expires_at) VALUES (:t, CAST(:u AS uuid), :h, now() + make_interval(secs => :s))"),
                            dict(t=tenant, u=u.id, h=token_digest(token), s=SESSION_ABSOLUTE_S))
            await audit(c, tenant, f"user:{u.id}", "auth.login", "users", u.id)
            failed = False
    if failed: raise refused                                  # raised after commit so the failure is recorded
    return {"token": token, "token_type": "Bearer", "expires_in": SESSION_ABSOLUTE_S, "idle_timeout": SESSION_IDLE_S, "roles": list(u.roles)}


async def revoke_sessions(c: AsyncConnection, tenant: str, user_id: str, *, keep: Optional[str] = None) -> None:
    await c.execute(text("UPDATE sessions SET revoked_at=now() WHERE tenant_id=:t AND user_id=CAST(:u AS uuid) AND revoked_at IS NULL AND (CAST(:k AS uuid) IS NULL OR id <> CAST(:k AS uuid))"),
                    dict(t=tenant, u=user_id, k=keep))


async def create_user(engine: AsyncEngine, tenant: str, username: str, password: str, roles: list[str], *, actor: str, display_name: str | None = None) -> str:
    async with _slots: hashed = await asyncio.to_thread(passwords.hash_password, password)
    uid = str(uuid.uuid4())
    async with engine.begin() as c:
        await set_actor(c, actor)
        await c.execute(text("INSERT INTO users (id, tenant_id, username, password_hash, roles, display_name) VALUES (CAST(:i AS uuid), :t, :u, :p, CAST(:r AS text[]), :d)"), dict(i=uid, t=tenant, u=username, p=hashed, r=roles, d=display_name))
    return uid
