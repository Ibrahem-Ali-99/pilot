"""Durable registry of operator-confirmed mappings (PostgreSQL). Every query is scoped by the caller's tenant; content is immutable, only status moves."""
from __future__ import annotations

import json
import uuid

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from pilot.mappings.semantics import assess
from pilot.resolution.mapping import ApprovedMapping, descriptor_key
from pilot.resolution.policy import RecoveryPolicy

POLICY_VERSION = RecoveryPolicy().version
M_COLS = ("id::text, connection, workflow_id, workflow_version_id::text, step_id, canonical_field, action, form_fp, descriptor, policy_version, version, status, request_id::text, evidence, "
          "created_by, created_at::text, confirmed_by, confirmed_at::text, revoked_by, revoked_at::text, supersedes::text")
R_COLS = "id::text, connection, workflow_id, workflow_version_id::text, step_id, execution_id::text, canonical_field, action, consequence, spec, scope_fp, candidates, reason, evidence, status, created_at::text, decided_at::text, decided_by"


class MappingError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail); self.status, self.detail = status, detail


# ---- worker side -------------------------------------------------------------------------------------------------
async def record_requests(engine: AsyncEngine, *, tenant: str, connection: str, workflow_id: str, workflow_version_id: str, step_id: str, execution_id: str | None, items: list[dict]) -> None:
    async with engine.begin() as c:
        for it in items:
            await c.execute(text("""INSERT INTO mapping_requests (tenant_id, connection, workflow_id, workflow_version_id, step_id, execution_id, canonical_field, action, consequence, spec, scope_fp, candidates, reason, evidence)
                VALUES (:t, :cn, :w, :v, :s, :e, :f, :a, :q, CAST(:spec AS jsonb), :fp, CAST(:cand AS jsonb), :r, CAST(:ev AS jsonb)) ON CONFLICT DO NOTHING"""),
                            dict(t=tenant, cn=connection, w=workflow_id, v=workflow_version_id, s=step_id, e=execution_id, f=it["canonical_field"], a=it["action"], q=it["consequence"],
                                 spec=json.dumps(it["spec"]), fp=it["scope_fp"], cand=json.dumps(it["candidates"]), r=it["reason"][:200], ev=json.dumps(it.get("evidence", {}))))


async def active_mappings(engine: AsyncEngine, *, tenant: str, connection: str, workflow_version_id: str, step_id: str, policy_version: str) -> list[ApprovedMapping]:
    async with engine.connect() as c:
        rows = (await c.execute(text("SELECT id::text, version, canonical_field, action, form_fp, descriptor FROM connector_mappings "
                                     "WHERE tenant_id=:t AND connection=:cn AND workflow_version_id=:v AND step_id=:s AND policy_version=:p AND status='ACTIVE' ORDER BY created_at"),
                                dict(t=tenant, cn=connection, v=workflow_version_id, s=step_id, p=policy_version))).all()
    return [ApprovedMapping(id=r.id, version=r.version, canonical_field=r.canonical_field, action=r.action, form_fp=r.form_fp, descriptor=r.descriptor) for r in rows]


# ---- control plane -----------------------------------------------------------------------------------------------
def _id(value: str) -> str:
    try: return str(uuid.UUID(value))
    except ValueError: raise MappingError(404, "not found") from None


async def list_requests(engine, tenant: str, status: str | None = None) -> list[dict]:
    async with engine.connect() as c:
        rows = (await c.execute(text(f"SELECT {R_COLS} FROM mapping_requests WHERE tenant_id=:t AND (CAST(:s AS text) IS NULL OR status=:s) ORDER BY created_at DESC LIMIT 2000"), dict(t=tenant, s=status))).all()
    return [dict(r._mapping) for r in rows]


async def get_request(c, tenant: str, request_id: str) -> dict:
    r = (await c.execute(text(f"SELECT {R_COLS} FROM mapping_requests WHERE id=CAST(:i AS uuid) AND tenant_id=:t"), dict(i=_id(request_id), t=tenant))).first()
    if not r: raise MappingError(404, "mapping request not found")
    return dict(r._mapping)


async def list_mappings(engine, tenant: str, status: str | None = None) -> list[dict]:
    async with engine.connect() as c:
        rows = (await c.execute(text(f"SELECT {M_COLS} FROM connector_mappings WHERE tenant_id=:t AND (CAST(:s AS text) IS NULL OR status=:s) ORDER BY created_at DESC LIMIT 2000"), dict(t=tenant, s=status))).all()
    return [dict(r._mapping) for r in rows]


async def get_mapping(c, tenant: str, mapping_id: str, *, lock: bool = False) -> dict:
    r = (await c.execute(text(f"SELECT {M_COLS} FROM connector_mappings WHERE id=CAST(:i AS uuid) AND tenant_id=:t" + (" FOR UPDATE" if lock else "")), dict(i=_id(mapping_id), t=tenant))).first()
    if not r: raise MappingError(404, "mapping not found")
    return dict(r._mapping)


async def history(engine, tenant: str, mapping_id: str) -> list[dict]:
    async with engine.connect() as c:
        await get_mapping(c, tenant, mapping_id)
        rows = (await c.execute(text("SELECT event, actor, details, created_at::text FROM mapping_events WHERE mapping_id=CAST(:i AS uuid) AND tenant_id=:t ORDER BY id"), dict(i=_id(mapping_id), t=tenant))).all()
    return [dict(r._mapping) for r in rows]


async def _event(c, tenant, mapping_id, event, actor, **details):
    await c.execute(text("INSERT INTO mapping_events (tenant_id, mapping_id, event, actor, details) VALUES (:t, CAST(:m AS uuid), :e, :a, CAST(:d AS jsonb))"), dict(t=tenant, m=mapping_id, e=event, a=actor, d=json.dumps(details)))


async def propose(engine, tenant: str, actor: str, request_id: str, candidate: int) -> dict:
    """A proposal may only name a control that was actually observed for this request; it authorises nothing until confirmed."""
    async with engine.begin() as c:
        req = await get_request(c, tenant, request_id)
        cand = next((x for x in req["candidates"] if x["index"] == candidate), None)
        if cand is None: raise MappingError(404, "candidate not found in this request")
        if cand["refused"]: raise MappingError(422, cand["refused"])
        verdict, why = assess(req["canonical_field"].replace("_", " "), cand["label"])
        if verdict == "conflict": raise MappingError(422, f"rejected: {why}")
        if sum(x["descriptor"] == cand["descriptor"] and x["form_fp"] == cand["form_fp"] for x in req["candidates"]) > 1: raise MappingError(422, "control is not distinguishable from another one")
        await c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), dict(k=f"{tenant}:{req['workflow_version_id']}:{req['step_id']}:{req['canonical_field']}:{req['action']}"))
        version = (await c.execute(text("SELECT coalesce(max(version),0)+1 FROM connector_mappings WHERE tenant_id=:t AND connection=:cn AND workflow_version_id=:v AND step_id=:s AND canonical_field=:f AND action=:a"),
                                   dict(t=tenant, cn=req["connection"], v=req["workflow_version_id"], s=req["step_id"], f=req["canonical_field"], a=req["action"]))).scalar_one()
        mid = str(uuid.uuid4())
        await c.execute(text("""INSERT INTO connector_mappings (id, tenant_id, connection, workflow_id, workflow_version_id, step_id, canonical_field, action, form_fp, descriptor, descriptor_key, policy_version, version, status, request_id, evidence, created_by)
            VALUES (CAST(:i AS uuid), :t, :cn, :w, :v, :s, :f, :a, :fp, CAST(:d AS jsonb), :dk, :p, :n, 'PROPOSED', CAST(:r AS uuid), CAST(:ev AS jsonb), :by)"""),
                        dict(i=mid, t=tenant, cn=req["connection"], w=req["workflow_id"], v=req["workflow_version_id"], s=req["step_id"], f=req["canonical_field"], a=req["action"], fp=cand["form_fp"], d=json.dumps(cand["descriptor"]),
                             dk=descriptor_key(cand["descriptor"]), p=POLICY_VERSION, n=version, r=req["id"], ev=json.dumps({"request_id": req["id"], "execution_id": req["execution_id"], "observed_label": cand["label"]}), by=actor))
        await _event(c, tenant, mid, "PROPOSED", actor, request_id=req["id"], candidate=candidate)
        return await get_mapping(c, tenant, mid)


async def confirm(engine, tenant: str, actor: str, mapping_id: str, *, supersede: bool = False) -> dict:
    try:
        async with engine.begin() as c:
            m = await get_mapping(c, tenant, mapping_id, lock=True)
            if m["status"] != "PROPOSED": raise MappingError(409, f"mapping is {m['status']}")
            observed = (await c.execute(text("SELECT evidence->>'observed_label' FROM connector_mappings WHERE id=CAST(:i AS uuid)"), dict(i=m["id"]))).scalar_one()
            verdict, why = assess(m["canonical_field"].replace("_", " "), observed or "")
            if verdict == "conflict": raise MappingError(422, f"rejected: {why}")
            old = (await c.execute(text("SELECT id::text FROM connector_mappings WHERE tenant_id=:t AND connection=:cn AND workflow_version_id=:v AND step_id=:s AND canonical_field=:f AND action=:a AND form_fp=:fp AND policy_version=:p AND status='ACTIVE' FOR UPDATE"),
                                   dict(t=tenant, cn=m["connection"], v=m["workflow_version_id"], s=m["step_id"], f=m["canonical_field"], a=m["action"], fp=m["form_fp"], p=m["policy_version"]))).scalar_one_or_none()
            if old and not supersede: raise MappingError(409, "an active mapping already exists for this field and form; confirm with supersede to replace it")
            if old:
                await c.execute(text("UPDATE connector_mappings SET status='SUPERSEDED' WHERE id=CAST(:i AS uuid)"), dict(i=old)); await _event(c, tenant, old, "SUPERSEDED", actor, by=m["id"])
            await c.execute(text("UPDATE connector_mappings SET status='ACTIVE', confirmed_by=:a, confirmed_at=now(), supersedes=CAST(:o AS uuid) WHERE id=CAST(:i AS uuid)"), dict(a=actor, o=old, i=m["id"]))
            await c.execute(text("UPDATE mapping_requests SET status='CONFIRMED', decided_at=now(), decided_by=:a WHERE id=CAST(:r AS uuid) AND tenant_id=:t AND status='OPEN'"), dict(a=actor, r=m["request_id"], t=tenant))
            await _event(c, tenant, m["id"], "CONFIRMED", actor, superseded=old)
            return await get_mapping(c, tenant, m["id"])
    except IntegrityError:
        raise MappingError(409, "conflicts with another active mapping: this control is already approved for a different field") from None


async def _close(engine, tenant: str, actor: str, mapping_id: str, expected: str, new: str) -> dict:
    async with engine.begin() as c:
        m = await get_mapping(c, tenant, mapping_id, lock=True)
        if m["status"] != expected: raise MappingError(409, f"mapping is {m['status']}")
        extra = ", revoked_by=:a, revoked_at=now()" if new == "REVOKED" else ""
        await c.execute(text(f"UPDATE connector_mappings SET status=:s{extra} WHERE id=CAST(:i AS uuid)"), dict(s=new, i=m["id"], **({"a": actor} if extra else {})))
        await _event(c, tenant, m["id"], new, actor)
        return await get_mapping(c, tenant, m["id"])


async def reject(engine, tenant: str, actor: str, mapping_id: str) -> dict: return await _close(engine, tenant, actor, mapping_id, "PROPOSED", "REJECTED")
async def revoke(engine, tenant: str, actor: str, mapping_id: str) -> dict: return await _close(engine, tenant, actor, mapping_id, "ACTIVE", "REVOKED")


async def reject_request(engine, tenant: str, actor: str, request_id: str) -> dict:
    async with engine.begin() as c:
        req = await get_request(c, tenant, request_id)
        if req["status"] != "OPEN": raise MappingError(409, f"request is {req['status']}")
        await c.execute(text("UPDATE mapping_requests SET status='REJECTED', decided_at=now(), decided_by=:a WHERE id=CAST(:i AS uuid)"), dict(a=actor, i=req["id"]))
        return await get_request(c, tenant, req["id"])
