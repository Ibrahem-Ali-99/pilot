"""Execution summaries are built only from persisted facts and are tenant-scoped."""
import uuid

from pilot.execution.coordinator import Coordinator
from pilot.observability import summary as S


async def test_summary_reports_persisted_facts_only_and_is_tenant_scoped(api_engine, worker_engine, seeded):
    k = f"obs-{uuid.uuid4().hex[:10]}"
    co = Coordinator(api_engine)
    eid, _ = await co.submit(tenant_id="ta", workflow_version_id=seeded["ta"]["id"], workflow_id="register_customer", input={"customer_id": "SRC-0001"}, input_fingerprint="f",
                             idempotency_key=k, business_key=k, deadline_s=60)
    d = await S.detail(api_engine, "ta", eid)
    assert d["state"] == "PENDING" and d["trigger_source"] == "manual" and d["workflow_version"] == 1 and d["workflow_id"] == "register_customer"
    assert d["queue_wait_s"] is None and d["duration_s"] is None and d["steps"] == [] and d["current_step"] is None      # nothing has run: no invented numbers
    w = Coordinator(worker_engine)
    for _ in range(50):
        cl = await w.claim("obs-worker")
        if cl is None or cl.execution_id == eid: break
    assert cl is not None and cl.execution_id == eid
    aid, _ = await w.begin_attempt(cl, "fetch_customer")
    d = await S.detail(api_engine, "ta", eid)
    step = d["steps"][0]
    assert d["current_step"] == "fetch_customer" and step["connection"] == "crm" and step["attempts"][0]["state"] == "RUNNING" and d["queue_wait_s"] >= 0
    await w.finish_attempt(cl, "fetch_customer", aid, state="FAILED", step_state="FAILED", error_category="TRANSIENT", error_message="503")
    d = await S.detail(api_engine, "ta", eid)
    assert d["steps"][0]["retry_reasons"] == ["TRANSIENT"]
    assert await S.detail(api_engine, "tb", eid) is None
    assert eid not in {x["id"] for x in await S.listing(api_engine, "tb", limit=200)}
