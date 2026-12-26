"""Authentication, authorization and the approval lifecycle against real PostgreSQL with the real database roles."""
import asyncio

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from apps.api.main import _state, app
from pilot.approvals import service as A
from pilot.auth import service as auth
from pilot.core.errors import ErrorCategory as EC, PilotError
from pilot.execution.coordinator import Coordinator
from pilot.integrations.http import ConnectionInfo
from pilot.workflows.registration import definition

PW = "a long enough test passphrase"
STEP = next(s for s in definition().steps if s.id == "update_crm")
CONN = ConnectionInfo("crm", "api", "http://crm:8000", ("GET", "PUT"), {}, "sandbox_crm@1", 1)


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def people(owner_engine, api_engine, seeded):
    _state["engine"], _state["co"] = api_engine, Coordinator(api_engine)
    async with owner_engine.begin() as c:
        await c.execute(text("UPDATE executions SET state='CANCELLED', cancel_requested=true, finished_at=now() WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELLED')"))
    out = {}
    for tenant, name, roles in (("ta", "admin", ["administrator"]), ("ta", "oper", ["operator"]), ("ta", "appr", ["approver", "operator"]), ("ta", "appr2", ["approver"]),
                                ("ta", "audit", ["auditor"]), ("tb", "appr", ["approver"])):
        out[f"{tenant}.{name}"] = await auth.create_user(api_engine, tenant, "p4-" + name, PW, roles, actor="test")
    return out


@pytest_asyncio.fixture(loop_scope="session")
async def client(people):
    auth._attempts.clear()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c: yield c


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def nothing_left_claimable(owner_engine):
    async with owner_engine.begin() as c:
        await c.execute(text("UPDATE executions SET state='CANCELLED', cancel_requested=true, finished_at=now() WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELLED')"))


async def login(client, who, password=PW):
    tenant, name = who.split(".")
    return await client.post("/v1/auth/login", json={"tenant": tenant, "username": "p4-" + name, "password": password})


async def bearer(client, who):
    return {"Authorization": f"Bearer {(await login(client, who)).json()['token']}"}


async def pause(api_engine, worker_engine, seeded, uniq, *, initiator="user:someone", ttl=600, distinct=False):
    """Submit, claim as a worker, record an operation intent and pause for approval."""
    api, worker = Coordinator(api_engine), Coordinator(worker_engine)
    key = uniq("appr")
    eid, _ = await api.submit(tenant_id="ta", workflow_version_id=seeded["ta"]["id"], workflow_id="register_customer", input={"customer_id": "SRC-0001"}, input_fingerprint=key,
                              idempotency_key=key, business_key=key, deadline_s=300, submitted_by=initiator)
    cl = await worker.claim("w-test")
    assert cl is not None and cl.execution_id == eid
    intent = await worker.ensure_intent(cl, step_id="update_crm", connection="crm", mutation="api.request:update_crm", fingerprint="fp", idempotency_key=None, business_key=key)
    policy = {"id": "builtin:test", "version": 1, "name": "test", "requires_distinct": distinct, "ttl_s": ttl, "risk": "high", "bind": []}
    aid = await A.request_and_pause(worker, cl, step=STEP, intent_id=intent["id"], conn=CONN, business_key=key, operation="api.request PUT", payload={"external_ref": "REG-000001"}, mappings=[], policy=policy)
    return worker, eid, aid, A.request_digest(cl, STEP, CONN, key, "api.request PUT", {"external_ref": "REG-000001"}, [], policy)


async def state_of(owner_engine, eid):
    async with owner_engine.connect() as c:
        return (await c.execute(text("SELECT state, error_category FROM executions WHERE id=CAST(:e AS uuid)"), dict(e=eid))).one()


# ------------------------------------------------------------------------------------------------ authentication
async def test_login_session_logout_and_generic_failures(client, owner_engine):
    wrong, unknown = await login(client, "ta.oper", "wrong passphrase here"), await client.post("/v1/auth/login", json={"tenant": "ta", "username": "nobody", "password": PW})
    assert wrong.status_code == unknown.status_code == 401 and wrong.json() == unknown.json()
    h = await bearer(client, "ta.oper")
    assert (await client.get("/v1/auth/me", headers=h)).json()["roles"] == ["operator"]
    async with owner_engine.connect() as c:
        stored = str((await c.execute(text("SELECT password_hash, (SELECT string_agg(token_sha256, ',') FROM sessions) FROM users WHERE username='p4-oper'"))).one())
    assert PW not in stored and h["Authorization"][7:] not in stored
    await client.post("/v1/auth/logout", headers=h)
    assert (await client.get("/v1/auth/me", headers=h)).status_code == 401


@pytest.mark.parametrize("sql", ["UPDATE sessions SET expires_at = now() - interval '1 second'", "UPDATE sessions SET last_seen_at = now() - interval '31 minutes'",
                                 "UPDATE users SET disabled_at = now() WHERE username='p4-audit'"])
async def test_expired_idle_or_disabled_sessions_are_refused(client, owner_engine, sql):
    h = await bearer(client, "ta.audit")
    async with owner_engine.begin() as c: await c.execute(text(sql))
    assert (await client.get("/v1/auth/me", headers=h)).status_code == 401
    async with owner_engine.begin() as c: await c.execute(text("UPDATE users SET disabled_at = NULL"))


async def test_account_locks_after_repeated_failures(client, owner_engine):
    for _ in range(5): assert (await login(client, "tb.appr", "wrong passphrase here")).status_code == 401
    assert (await login(client, "tb.appr")).status_code == 401                    # correct password, still the generic answer
    async with owner_engine.begin() as c:
        await c.execute(text("UPDATE users SET locked_until = now() - interval '1 second', failed_logins = 0 WHERE tenant_id='tb'"))
    assert (await login(client, "tb.appr")).status_code == 200


async def test_service_keys_expire_are_revocable_and_never_human(client, owner_engine):
    admin = await bearer(client, "ta.admin")
    made = (await client.post("/v1/service-keys", json={"name": "p4-int", "roles": ["integration"], "ttl_days": 1}, headers=admin)).json()
    h = {"Authorization": f"Bearer {made['key']}"}
    me = (await client.get("/v1/auth/me", headers=h)).json()
    assert me["permissions"] == ["execution.submit"]
    assert (await client.post("/v1/service-keys", json={"name": "p4-bad", "roles": ["approver"]}, headers=admin)).status_code == 422
    await client.delete(f"/v1/service-keys/{made['id']}", headers=admin)
    assert (await client.get("/v1/auth/me", headers=h)).status_code == 401


async def test_role_boundaries(client, people):
    oper, admin, aud = await bearer(client, "ta.oper"), await bearer(client, "ta.admin"), await bearer(client, "ta.audit")
    some = "00000000-0000-0000-0000-000000000000"
    for headers, method, path in ((oper, "get", "/v1/users"), (oper, "post", f"/v1/approvals/{some}/approve"), (oper, "get", "/v1/audit"), (admin, "post", f"/v1/approvals/{some}/approve"),
                                  (admin, "post", "/v1/executions"), (aud, "post", f"/v1/exceptions/{some}/actions"), (aud, "post", "/v1/connections/crm/disable"), (aud, "post", f"/v1/approvals/{some}/reject")):
        kw = {"json": {}} if method == "post" else {}
        assert (await getattr(client, method)(path, headers=headers, **kw)).status_code == 403, path
    assert (await client.patch(f"/v1/users/{people['ta.admin']}", json={"roles": ["approver"]}, headers=admin)).status_code == 403          # no self-escalation


# ------------------------------------------------------------------------------------------------ approval lifecycle
async def test_approval_views_show_the_workflow_version(client, api_engine, worker_engine, seeded, uniq):
    """Brief section 11: the preview identifies the workflow version the approval is bound to."""
    _, _, aid, _ = await pause(api_engine, worker_engine, seeded, uniq)
    appr = await bearer(client, "ta.appr")
    one = (await client.get(f"/v1/approvals/{aid}", headers=appr)).json()
    listed = next(a for a in (await client.get("/v1/approvals", params={"status": "PENDING"}, headers=appr)).json() if a["id"] == aid)
    inbox = next(a for a in (await client.get("/v1/inbox/approvals", params={"limit": 100}, headers=appr)).json()["items"] if a["id"] == aid)
    assert one["workflow_version"] == listed["workflow_version"] == inbox["workflow_version"] == seeded["ta"]["version"]


async def test_approve_resume_consume_once(client, api_engine, worker_engine, owner_engine, seeded, uniq):
    worker, eid, aid, digest = await pause(api_engine, worker_engine, seeded, uniq)
    assert (await state_of(owner_engine, eid)).state == "AWAITING_APPROVAL" and await worker.claim("w-test") is None          # nothing holds the execution
    appr = await bearer(client, "ta.appr")
    assert (await client.post(f"/v1/approvals/{aid}/approve", json={"reason": "checked"}, headers=appr)).status_code == 200
    cl = await worker.claim("w-test-2")
    assert cl is not None and cl.execution_id == eid and cl.state_before == "AWAITING_APPROVAL"
    with pytest.raises(PilotError) as wrong:
        await A.consume(worker, cl, aid, "0" * 64)                                                                             # substituted payload
    assert wrong.value.category == EC.APPROVAL_INVALID
    await A.consume(worker, cl, aid, digest)
    with pytest.raises(PilotError):
        await A.consume(worker, cl, aid, digest)                                                                               # replay
    events = (await client.get("/v1/audit", headers=await bearer(client, "ta.audit"), params={"limit": 500})).json()
    assert {"approval.pending", "approval.approved", "approval.consumed", "execution.resumed_after_approval"} <= {e["action"] for e in events}


async def test_approval_cannot_cross_executions(client, api_engine, worker_engine, seeded, uniq):
    w1, e1, a1, d1 = await pause(api_engine, worker_engine, seeded, uniq)
    w2, e2, a2, d2 = await pause(api_engine, worker_engine, seeded, uniq)
    appr = await bearer(client, "ta.appr")
    await client.post(f"/v1/approvals/{a1}/approve", json={}, headers=appr)
    await client.post(f"/v1/approvals/{a2}/approve", json={}, headers=appr)
    claims = {c.execution_id: c for c in [await w1.claim("w-a"), await w1.claim("w-b")] if c}
    with pytest.raises(PilotError):
        await A.consume(w1, claims[e2], a1, d1)


async def test_competing_decisions_one_wins(client, api_engine, worker_engine, owner_engine, seeded, uniq):
    _, eid, aid, _ = await pause(api_engine, worker_engine, seeded, uniq)
    a, b = await bearer(client, "ta.appr"), await bearer(client, "ta.appr2")
    r = await asyncio.gather(client.post(f"/v1/approvals/{aid}/approve", json={}, headers=a), client.post(f"/v1/approvals/{aid}/reject", json={}, headers=b))
    assert sorted(x.status_code for x in r) == [200, 409]


async def test_cross_tenant_and_initiator_rules(client, api_engine, worker_engine, owner_engine, seeded, people, uniq):
    _, eid, aid, _ = await pause(api_engine, worker_engine, seeded, uniq, initiator=f"user:{people['ta.appr']}", distinct=True)
    other = await bearer(client, "tb.appr")
    assert (await client.get(f"/v1/approvals/{aid}", headers=other)).status_code == 404
    assert (await client.post(f"/v1/approvals/{aid}/approve", json={}, headers=other)).status_code == 404
    assert (await client.post(f"/v1/approvals/{aid}/approve", json={}, headers=await bearer(client, "ta.appr"))).status_code == 403          # own operation
    assert (await state_of(owner_engine, eid)).state == "AWAITING_APPROVAL"
    assert (await client.post(f"/v1/approvals/{aid}/approve", json={}, headers=await bearer(client, "ta.appr2"))).status_code == 200


@pytest.mark.parametrize("action,category", [("reject", "APPROVAL_REJECTED"), ("revoke", "APPROVAL_REVOKED")])
async def test_reject_and_revoke_end_the_execution(client, api_engine, worker_engine, owner_engine, seeded, uniq, action, category):
    worker, eid, aid, _ = await pause(api_engine, worker_engine, seeded, uniq)
    assert (await client.post(f"/v1/approvals/{aid}/{action}", json={}, headers=await bearer(client, "ta.appr"))).status_code == 200
    assert tuple(await state_of(owner_engine, eid)) == ("FAILED", category) and await worker.claim("w-test") is None


async def test_expiry_and_cancellation(client, api_engine, worker_engine, owner_engine, seeded, uniq):
    worker, eid, aid, _ = await pause(api_engine, worker_engine, seeded, uniq, ttl=1)
    _, cancelled, other, _ = await pause(api_engine, worker_engine, seeded, uniq)
    assert await Coordinator(api_engine).cancel("ta", cancelled, requested_by="t") == "CANCELLED"
    appr = await bearer(client, "ta.appr")
    assert (await client.post(f"/v1/approvals/{other}/approve", json={}, headers=appr)).status_code == 409
    await asyncio.sleep(1.2)
    assert (await client.post(f"/v1/approvals/{aid}/approve", json={}, headers=appr)).status_code == 409
    await A.sweep(api_engine)
    assert tuple(await state_of(owner_engine, eid)) == ("FAILED", "APPROVAL_EXPIRED")
    assert (await client.get(f"/v1/approvals/{other}", headers=appr)).json()["status"] == "SUPERSEDED"


async def test_approver_losing_the_role_invalidates_an_approval(client, api_engine, worker_engine, owner_engine, seeded, uniq):
    worker, eid, aid, digest = await pause(api_engine, worker_engine, seeded, uniq)
    await client.post(f"/v1/approvals/{aid}/approve", json={}, headers=await bearer(client, "ta.appr2"))
    cl = await worker.claim("w-test")
    async with owner_engine.begin() as c: await c.execute(text("UPDATE users SET roles = ARRAY['operator'] WHERE username='p4-appr2'"))
    with pytest.raises(PilotError):
        await A.consume(worker, cl, aid, digest)
    async with owner_engine.begin() as c: await c.execute(text("UPDATE users SET roles = ARRAY['approver'] WHERE username='p4-appr2'"))


async def test_database_guards_hold_without_the_application(api_engine, worker_engine, seeded, uniq):
    _, _, aid, _ = await pause(api_engine, worker_engine, seeded, uniq)
    for engine, sql in ((worker_engine, "UPDATE approvals SET status='APPROVED' WHERE id=CAST(:i AS uuid)"), (worker_engine, "UPDATE approvals SET payload='{}' WHERE id=CAST(:i AS uuid)"),
                        (worker_engine, "DELETE FROM approvals WHERE id=CAST(:i AS uuid)"), (api_engine, "UPDATE approvals SET status='CONSUMED' WHERE id=CAST(:i AS uuid)"),
                        (api_engine, "UPDATE approvals SET digest='x' WHERE id=CAST(:i AS uuid)"), (worker_engine, "UPDATE users SET roles=ARRAY['approver'] WHERE id=CAST(:i AS uuid)"),
                        (worker_engine, "SELECT password_hash FROM users WHERE id=CAST(:i AS uuid)"), (api_engine, "DELETE FROM audit_events WHERE resource_id=CAST(:i AS text)")):
        with pytest.raises(DBAPIError):
            async with engine.begin() as c: await c.execute(text(sql), dict(i=aid))


async def test_exceptions_have_no_path_to_success(client, api_engine, worker_engine, owner_engine, seeded, uniq):
    _, eid, aid, _ = await pause(api_engine, worker_engine, seeded, uniq)
    await client.post(f"/v1/approvals/{aid}/reject", json={}, headers=await bearer(client, "ta.appr"))
    oper = await bearer(client, "ta.oper")
    x = next(e for e in (await client.get("/v1/exceptions", headers=oper)).json() if e["execution_id"] == eid)
    assert x["category"] == "revoked_authorization" and x["status"] == "OPEN"
    for bad in ("succeed", "force_success", "resolve"):
        assert (await client.post(f"/v1/exceptions/{x['id']}/actions", json={"action": bad}, headers=oper)).status_code == 422
    closed = await client.post(f"/v1/exceptions/{x['id']}/actions", json={"action": "cancel", "note": "not wanted"}, headers=oper)
    assert closed.json()["status"] == "CLOSED_UNRESOLVED" and (await state_of(owner_engine, eid)).state == "FAILED"
    assert (await client.get(f"/v1/exceptions/{x['id']}", headers=await bearer(client, "tb.appr"))).status_code == 404
