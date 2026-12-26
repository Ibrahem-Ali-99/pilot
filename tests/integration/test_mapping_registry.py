"""Phase 2C mapping lifecycle through the authenticated control plane, against PostgreSQL (pilot_migtest) with the real api / worker roles."""
import hashlib, pathlib, sys, uuid

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from apps.api.main import _state, app
from pilot.mappings import registry
from pilot.resolution.mapping import descriptor_key

KEYS = {"op": "key-operator-a", "sub": "key-submitter-a", "other": "key-operator-b"}


@pytest_asyncio.fixture(scope="session")
async def ids(owner_engine, seeded):
    async with owner_engine.begin() as c:
        for name, tenant, can in (("op", "ta", True), ("sub", "ta", False), ("other", "tb", True)):
            await c.execute(text("INSERT INTO api_identities (tenant_id,name,key_sha256,can_manage_mappings,roles) VALUES (:t,:n,:k,:m,ARRAY['operator']) ON CONFLICT DO NOTHING"),
                            dict(t=tenant, n="map-" + name, k=hashlib.sha256(KEYS[name].encode()).hexdigest(), m=can))
    return seeded


@pytest_asyncio.fixture(scope="session")
async def client(api_engine, ids):
    _state["engine"] = api_engine
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c: yield c


def auth(who): return {"Authorization": f"Bearer {KEYS[who]}"}


def desc(label): return {"tag": "input", "role": "textbox", "input_type": "text", "label": label, "section": "client record"}


def item(field, scope, labels=("registered trading entity", "nickname")):
    return {"canonical_field": field, "action": "fill", "consequence": "MODERATE", "spec": {"purpose": field}, "reason": "no control identified", "scope_fp": scope, "evidence": {"path": "/register"},
            "candidates": [{"index": i, "descriptor": desc(x), "form_fp": "fp-" + scope, "label": x, "section": "client record", "refused": "" if i == 0 else "label identifies another field"} for i, x in enumerate(labels)]}


async def new_request(worker_engine, ids, field="company_name", tenant="ta", scope=None):
    scope = scope or uuid.uuid4().hex[:12]
    await registry.record_requests(worker_engine, tenant=tenant, connection="portal", workflow_id="register_customer", workflow_version_id=ids[tenant]["id"], step_id="register", execution_id=None, items=[item(field, scope)])
    return scope


async def request_id(client, scope, who="op"):
    rows = (await client.get("/v1/mapping-requests", headers=auth(who))).json()
    return next(r["id"] for r in rows if r["scope_fp"] == scope)


async def active(worker_engine, ids, scope, tenant="ta", policy="2c.1", connection="portal"):
    got = await registry.active_mappings(worker_engine, tenant=tenant, connection=connection, workflow_version_id=ids[tenant]["id"], step_id="register", policy_version=policy)
    return [m for m in got if m.form_fp == "fp-" + scope]


async def test_full_lifecycle_with_history(client, worker_engine, ids):
    scope = await new_request(worker_engine, ids); rid = await request_id(client, scope)
    m = (await client.post(f"/v1/mapping-requests/{rid}/propose", json={"candidate": 0}, headers=auth("sub"))).json()
    assert m["status"] == "PROPOSED" and m["version"] == 1 and await active(worker_engine, ids, scope) == []          # a proposal authorises nothing
    assert (await client.post(f"/v1/mappings/{m['id']}/confirm", json={}, headers=auth("sub"))).status_code == 403     # submitting executions is not approving mappings
    c = await client.post(f"/v1/mappings/{m['id']}/confirm", json={}, headers=auth("op"))
    assert c.status_code == 200 and c.json()["status"] == "ACTIVE" and c.json()["confirmed_by"] == "map-op"
    assert [x.descriptor["label"] for x in await active(worker_engine, ids, scope)] == ["registered trading entity"]
    r = await client.post(f"/v1/mappings/{m['id']}/revoke", json={}, headers=auth("op"))
    assert r.json()["status"] == "REVOKED" and await active(worker_engine, ids, scope) == []
    assert [e["event"] for e in (await client.get(f"/v1/mappings/{m['id']}/history", headers=auth("op"))).json()] == ["PROPOSED", "CONFIRMED", "REVOKED"]
    assert (await client.post(f"/v1/mappings/{m['id']}/confirm", json={}, headers=auth("op"))).status_code == 409     # revoked cannot be revived


async def test_rejected_proposal_and_refused_candidate(client, worker_engine, ids):
    scope = await new_request(worker_engine, ids); rid = await request_id(client, scope)
    bad = await client.post(f"/v1/mapping-requests/{rid}/propose", json={"candidate": 1}, headers=auth("op"))
    assert bad.status_code == 422 and "another field" in bad.json()["detail"]
    assert (await client.post(f"/v1/mapping-requests/{rid}/propose", json={"candidate": 9}, headers=auth("op"))).status_code == 404
    m = (await client.post(f"/v1/mapping-requests/{rid}/propose", json={"candidate": 0}, headers=auth("op"))).json()
    assert (await client.post(f"/v1/mappings/{m['id']}/reject", json={}, headers=auth("op"))).json()["status"] == "REJECTED"
    assert await active(worker_engine, ids, scope) == []


async def test_conflicting_mapping_requires_explicit_supersede(client, worker_engine, ids):
    scope = await new_request(worker_engine, ids); rid = await request_id(client, scope)
    a = (await client.post(f"/v1/mapping-requests/{rid}/propose", json={"candidate": 0}, headers=auth("op"))).json()
    b = (await client.post(f"/v1/mapping-requests/{rid}/propose", json={"candidate": 0}, headers=auth("op"))).json()
    assert b["version"] == a["version"] + 1
    assert (await client.post(f"/v1/mappings/{a['id']}/confirm", json={}, headers=auth("op"))).status_code == 200
    assert (await client.post(f"/v1/mappings/{b['id']}/confirm", json={}, headers=auth("op"))).status_code == 409
    ok = await client.post(f"/v1/mappings/{b['id']}/confirm", json={"supersede": True}, headers=auth("op"))
    assert ok.status_code == 200 and ok.json()["supersedes"] == a["id"]
    assert [m.id for m in await active(worker_engine, ids, scope)] == [b["id"]]
    assert (await client.get(f"/v1/mappings/{a['id']}", headers=auth("op"))).json()["status"] == "SUPERSEDED"


async def test_one_control_cannot_be_approved_for_two_fields(client, worker_engine, ids):
    scope = uuid.uuid4().hex[:12]
    await new_request(worker_engine, ids, "company_name", scope=scope); await new_request(worker_engine, ids, "full_name", scope=scope)
    rows = [r for r in (await client.get("/v1/mapping-requests", headers=auth("op"))).json() if r["scope_fp"] == scope]
    ms = [(await client.post(f"/v1/mapping-requests/{r['id']}/propose", json={"candidate": 0}, headers=auth("op"))).json() for r in rows]
    assert (await client.post(f"/v1/mappings/{ms[0]['id']}/confirm", json={}, headers=auth("op"))).status_code == 200
    assert (await client.post(f"/v1/mappings/{ms[1]['id']}/confirm", json={"supersede": True}, headers=auth("op"))).status_code == 409


async def test_tenant_isolation(client, worker_engine, ids):
    scope = await new_request(worker_engine, ids); rid = await request_id(client, scope)
    assert all(r["scope_fp"] != scope for r in (await client.get("/v1/mapping-requests", headers=auth("other"))).json())
    assert (await client.get(f"/v1/mapping-requests/{rid}", headers=auth("other"))).status_code == 404
    assert (await client.post(f"/v1/mapping-requests/{rid}/propose", json={"candidate": 0}, headers=auth("other"))).status_code == 404
    m = (await client.post(f"/v1/mapping-requests/{rid}/propose", json={"candidate": 0}, headers=auth("op"))).json()
    for verb in ("confirm", "reject", "revoke"):
        assert (await client.post(f"/v1/mappings/{m['id']}/{verb}", json={}, headers=auth("other"))).status_code == 404
    assert (await client.get(f"/v1/mappings/{m['id']}/history", headers=auth("other"))).status_code == 404
    await client.post(f"/v1/mappings/{m['id']}/confirm", json={}, headers=auth("op"))
    assert await active(worker_engine, ids, scope, tenant="tb") == []
    assert await active(worker_engine, ids, scope, connection="crm") == [] and await active(worker_engine, ids, scope, policy="2b.1") == []


async def test_requests_are_not_duplicated_by_repeat_executions(client, worker_engine, ids):
    scope = await new_request(worker_engine, ids); await new_request(worker_engine, ids, scope=scope)
    assert sum(r["scope_fp"] == scope for r in (await client.get("/v1/mapping-requests", headers=auth("op"))).json()) == 1


async def test_database_enforces_immutability_and_least_privilege(client, worker_engine, api_engine, owner_engine, ids):
    scope = await new_request(worker_engine, ids); rid = await request_id(client, scope)
    m = (await client.post(f"/v1/mapping-requests/{rid}/propose", json={"candidate": 0}, headers=auth("op"))).json()
    for engine, sql in ((worker_engine, "UPDATE connector_mappings SET status='ACTIVE' WHERE id=CAST(:i AS uuid)"),
                        (api_engine, "UPDATE connector_mappings SET descriptor='{}' WHERE id=CAST(:i AS uuid)"),
                        (owner_engine, "UPDATE connector_mappings SET canonical_field='x' WHERE id=CAST(:i AS uuid)"),
                        (owner_engine, "DELETE FROM mapping_events WHERE mapping_id=CAST(:i AS uuid)"),
                        (api_engine, "UPDATE api_identities SET can_manage_mappings=true WHERE name='map-sub' AND CAST(:i AS uuid) IS NOT NULL")):
        with pytest.raises(DBAPIError):
            async with engine.begin() as c: await c.execute(text(sql), dict(i=m["id"]))


def test_descriptor_key_is_stable():
    assert descriptor_key(desc("a")) == descriptor_key(dict(reversed(list(desc("a").items()))))
