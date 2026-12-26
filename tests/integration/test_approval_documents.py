"""An approver can open exactly the document bytes the approval is bound to, and nothing else. Real PostgreSQL, real database roles."""
import hashlib

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from apps.api.main import _state
from pilot.approvals import service as A
from pilot.execution.coordinator import Coordinator

from pilot.auth import service as auth
from test_phase4_oversight import CONN, PW, STEP, client, nothing_left_claimable  # noqa: F401

LETTER = b"%PDF-1.4\n% SYNTHETIC bank letter. Account holder: Example Trading.\n"
OTHER = b"%PDF-1.4\n% another supplier's letter\n"
SHA, OTHER_SHA = hashlib.sha256(LETTER).hexdigest(), hashlib.sha256(OTHER).hexdigest()


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def people(owner_engine, api_engine, seeded):
    _state["engine"], _state["co"] = api_engine, Coordinator(api_engine)
    for tenant, name, roles in (("ta", "oper", ["operator"]), ("ta", "appr", ["approver"]), ("ta", "audit", ["auditor"]), ("tb", "appr", ["approver"])):
        await auth.create_user(api_engine, tenant, "doc-" + name, PW, roles, actor="test")


async def bearer(client, who):  # noqa: F811
    tenant, name = who.split(".")
    r = await client.post("/v1/auth/login", json={"tenant": tenant, "username": "doc-" + name, "password": PW})
    return {"Authorization": f"Bearer {r.json()['token']}"}


async def paused(api_engine, worker_engine, seeded, uniq, files):
    api, worker = Coordinator(api_engine), Coordinator(worker_engine)
    key = uniq("docs")
    eid, _ = await api.submit(tenant_id="ta", workflow_version_id=seeded["ta"]["id"], workflow_id="register_customer", input={"customer_id": "SRC-0001"}, input_fingerprint=key,
                              idempotency_key=key, business_key=key, deadline_s=300, submitted_by="user:someone")
    cl = await worker.claim("w-docs")
    assert cl is not None and cl.execution_id == eid
    intent = await worker.ensure_intent(cl, step_id="update_crm", connection="crm", mutation="api.request:update_crm", fingerprint="fp", idempotency_key=None, business_key=key)
    await worker.keep_documents("ta", [(SHA, "application/pdf", LETTER), (OTHER_SHA, "application/pdf", OTHER)])
    policy = {"id": "builtin:test", "version": 1, "name": "test", "requires_distinct": False, "ttl_s": 600, "risk": "high", "bind": []}
    return await A.request_and_pause(worker, cl, step=STEP, intent_id=intent["id"], conn=CONN, business_key=key, operation="api.request PUT",
                                     payload={"bound": {"steps.check_documents.output.files": files}}, mappings=[], policy=policy)


async def test_only_a_listed_document_is_served_and_only_to_people_who_may_see_it(client, api_engine, worker_engine, seeded, uniq):  # noqa: F811
    aid = await paused(api_engine, worker_engine, seeded, uniq, [{"doc_type": "bank_letter", "sha256": SHA, "content_type": "application/pdf", "size": len(LETTER)}])
    url = f"/v1/approvals/{aid}/documents/{SHA}"
    for who in ("ta.appr", "ta.audit"):
        r = await client.get(url, headers=await bearer(client, who))
        assert r.status_code == 200 and r.content == LETTER
        assert r.headers["cache-control"] == "no-store"                                                        # never kept by a browser or proxy
        assert r.headers["content-disposition"].startswith("attachment") and r.headers["x-content-type-options"] == "nosniff" and r.headers["content-type"] == "application/octet-stream"
    assert (await client.get(url, headers=await bearer(client, "ta.oper"))).status_code == 403
    assert (await client.get(url)).status_code == 401
    assert (await client.get(url, headers=await bearer(client, "tb.appr"))).status_code == 404                    # another tenant
    mine = await bearer(client, "ta.appr")
    assert (await client.get(f"/v1/approvals/{aid}/documents/{OTHER_SHA}", headers=mine)).status_code == 404       # held, but not part of this request
    assert (await client.get(f"/v1/approvals/{aid}/documents/{'0' * 64}", headers=mine)).status_code == 404


async def test_the_api_cannot_write_document_bytes_and_nobody_can_change_them(api_engine, worker_engine):
    await Coordinator(worker_engine).keep_documents("ta", [(SHA, "application/pdf", LETTER)])                    # repeating is harmless
    for engine, sql in ((api_engine, "INSERT INTO approval_documents (tenant_id, sha256, content_type, content) VALUES ('ta', 'x', 'x', 'x')"),
                        (api_engine, "DELETE FROM approval_documents"), (worker_engine, "UPDATE approval_documents SET content = 'x'")):
        with pytest.raises(DBAPIError):
            async with engine.begin() as c:
                await c.execute(text(sql))


async def test_bytes_that_no_longer_match_the_approved_fingerprint_are_not_served(client, api_engine, worker_engine, seeded, uniq):  # noqa: F811
    approved = hashlib.sha256(uniq("approved").encode()).hexdigest()
    await Coordinator(worker_engine).keep_documents("ta", [(approved, "application/pdf", b"%PDF-1.4\n% something else\n")])
    aid = await paused(api_engine, worker_engine, seeded, uniq, [{"doc_type": "bank_letter", "sha256": approved, "content_type": "application/pdf", "size": 1}])
    assert (await client.get(f"/v1/approvals/{aid}/documents/{approved}", headers=await bearer(client, "ta.appr"))).status_code == 404
