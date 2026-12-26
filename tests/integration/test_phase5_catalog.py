"""Read APIs for a future frontend: tenant-scoped, permission-checked, paginated, and free of secrets and internal digests."""
import json

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text

from apps.api.main import _state, app
from pilot.auth import service as auth
from pilot.execution.coordinator import Coordinator

PW = "a long enough test passphrase"
pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest_asyncio.fixture(loop_scope="session")
async def api(api_engine, seeded, uniq):
    _state["engine"], _state["co"] = api_engine, Coordinator(api_engine)
    auth._attempts.clear()
    who = {}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        for tenant, role in (("ta", "auditor"), ("tb", "auditor"), ("ta", "integration_only")):
            name = uniq("cat").replace("-", "")
            await auth.create_user(api_engine, tenant, name, PW, [] if role == "integration_only" else [role], actor="test")
            token = (await c.post("/v1/auth/login", json={"tenant": tenant, "username": name, "password": PW})).json()["token"]
            who[f"{tenant}.{role}"] = {"Authorization": f"Bearer {token}"}
        yield c, who


async def submit(api_engine, seeded, uniq, tenant="ta"):
    key = uniq("cat")
    eid, _ = await Coordinator(api_engine).submit(tenant_id=tenant, workflow_version_id=seeded[tenant]["id"], workflow_id="register_customer", input={"customer_id": "SRC-0001"},
                                                  input_fingerprint=key, idempotency_key=key, business_key=key, deadline_s=300, submitted_by="user:x")
    return eid, key


async def test_history_is_paginated_filtered_and_tenant_scoped(api, api_engine, seeded, uniq):
    c, who = api
    eid, key = await submit(api_engine, seeded, uniq)
    await submit(api_engine, seeded, uniq)
    page = (await c.get("/v1/history", params={"workflow_id": "register_customer", "limit": 1}, headers=who["ta.auditor"])).json()
    assert page["total"] >= 2 and len(page["items"]) == 1 and page["limit"] == 1 and page["offset"] == 0
    mine = (await c.get("/v1/history", params={"business_key": key}, headers=who["ta.auditor"])).json()
    assert [i["id"] for i in mine["items"]] == [eid] and mine["total"] == 1
    other = (await c.get("/v1/history", params={"business_key": key}, headers=who["tb.auditor"])).json()
    assert other == {"items": [], "total": 0, "limit": 50, "offset": 0}
    assert (await c.get("/v1/history", params={"limit": 1000}, headers=who["ta.auditor"])).status_code == 422


async def test_catalog_and_graph_describe_the_workflow_without_credentials(api):
    c, who = api
    items = (await c.get("/v1/catalog/workflows", headers=who["ta.auditor"])).json()
    wf = next(w for w in items if w["workflow_id"] == "register_customer")
    assert wf["published_version"] >= 1 and "customer_id" in wf["inputs"]
    graph = (await c.get(f"/v1/catalog/workflows/register_customer/versions/{wf['published_version']}/graph", headers=who["ta.auditor"])).json()
    ids = {n["id"] for n in graph["nodes"]}
    assert ids and all(a in ids and b in ids for a, b in graph["edges"])
    assert "SECRET" not in json.dumps(graph).upper() and "PASSWORD" not in json.dumps(graph).upper()
    assert (await c.get("/v1/catalog/workflows/register_customer/versions/999/graph", headers=who["ta.auditor"])).status_code == 404


async def test_statistics_and_inboxes(api, api_engine, seeded, uniq):
    c, who = api
    await submit(api_engine, seeded, uniq)
    stats = (await c.get("/v1/statistics", headers=who["ta.auditor"])).json()
    row = next(w for w in stats["workflows"] if w["workflow_id"] == "register_customer")
    assert row["total"] == sum(row["states"].values()) and set(row["assistance"]) == {"zero_touch", "approval_assisted"}
    for path in ("/v1/inbox/approvals", "/v1/inbox/exceptions"):
        body = (await c.get(path, headers=who["ta.auditor"])).json()
        assert set(body) == {"items", "total", "limit", "offset"}
        assert all("digest" not in i for i in body["items"])


async def test_every_read_needs_its_permission(api):
    c, who = api
    for path in ("/v1/history", "/v1/statistics", "/v1/catalog/workflows", "/v1/inbox/approvals", "/v1/inbox/exceptions"):
        assert (await c.get(path, headers=who["ta.integration_only"])).status_code == 403
        assert (await c.get(path)).status_code == 401


async def test_an_execution_behind_a_held_business_key_says_why_it_waits(api, api_engine, owner_engine, seeded, uniq):
    c, who = api
    key = uniq("held")

    async def queue(tenant: str) -> str:
        eid, _ = await Coordinator(api_engine).submit(tenant_id=tenant, workflow_version_id=seeded[tenant]["id"], workflow_id="register_customer", input={"customer_id": "SRC-0001"},
                                                      input_fingerprint=key, idempotency_key=uniq("held"), business_key=key, deadline_s=300, submitted_by="user:x")
        return eid

    async def views(eid: str, headers: dict) -> list:
        history = (await c.get("/v1/history", params={"business_key": key}, headers=headers)).json()["items"]
        return [(await c.get(f"/v1/executions/{eid}", headers=headers)).json()["waiting_on"],
                (await c.get(f"/v1/executions/{eid}/summary", headers=headers)).json()["waiting_on"],
                next(e for e in (await c.get("/v1/executions", params={"limit": 500}, headers=headers)).json() if e["id"] == eid)["waiting_on"],
                next(i for i in history if i["id"] == eid)["waiting_on"]]

    holder, waiter, elsewhere = await queue("ta"), await queue("ta"), await queue("tb")
    assert await views(waiter, who["ta.auditor"]) == [None] * 4                      # nothing holds the key yet
    async with owner_engine.begin() as db:
        await db.execute(text("UPDATE executions SET state='AWAITING_APPROVAL' WHERE id=CAST(:e AS uuid)"), {"e": holder})
    try:
        expected = {"reason": "business_key_held", "execution_id": holder, "state": "AWAITING_APPROVAL"}
        assert await views(waiter, who["ta.auditor"]) == [expected] * 4
        assert await views(holder, who["ta.auditor"]) == [None] * 4
        assert await views(elsewhere, who["tb.auditor"]) == [None] * 4                # another tenant's holder is neither a cause nor visible
    finally:
        async with owner_engine.begin() as db:
            await db.execute(text("UPDATE executions SET state='FAILED' WHERE id=ANY(CAST(:e AS uuid[]))"), {"e": [holder, waiter, elsewhere]})
