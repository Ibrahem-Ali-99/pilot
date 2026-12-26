"""Phase 3 connection management against real PostgreSQL: tenant scope, approved destinations / credential references, versioning, disable, pinning."""
import pytest
from sqlalchemy import text

from pilot.connectors import connections as C
from pilot.core.errors import ErrorCategory as EC, PilotError
from pilot.execution.coordinator import Coordinator
from pilot.workflows.fulfillment import definition
from pilot.workflows.store import publish_version, register_version

OMS = dict(connector="order_management@1", base_origin="http://oms:8000", allowed_methods=["GET", "PUT"], secret_refs={"bearer": "OMS_TOKEN"})


@pytest.fixture(scope="module")
async def p3(owner_engine, api_engine, seeded):
    async with owner_engine.begin() as c:
        for t in ("ta", "tb"):
            for o in ("http://oms:8000", "http://warehouse:8000"):
                await c.execute(text("INSERT INTO approved_origins VALUES (:t,:o) ON CONFLICT DO NOTHING"), dict(t=t, o=o))
        for n in ("OMS_TOKEN", "WH_USER", "WH_PASSWORD"):
            await c.execute(text("INSERT INTO secret_grants VALUES ('ta',:n) ON CONFLICT DO NOTHING"), dict(n=n))
    await C.create(api_engine, "ta", "oms", actor="t", **OMS)
    await C.create(api_engine, "ta", "warehouse", actor="t", connector="warehouse_portal@1", base_origin="http://warehouse:8000", allowed_methods=["GET"],
                   secret_refs={"username": "WH_USER", "password": "WH_PASSWORD"})
    v = await register_version(api_engine, "ta", definition()); await publish_version(api_engine, "ta", "sync_fulfillment", v["version"])
    return v


def step(sid): return next(s for s in definition().steps if s.id == sid)


async def claim(api_engine, worker_engine, wv, key):
    co = Coordinator(api_engine)
    eid, _ = await co.submit(tenant_id="ta", workflow_version_id=wv["id"], workflow_id="sync_fulfillment", input={"order_id": "ORD-00001"}, input_fingerprint="f", idempotency_key=key, business_key=key, deadline_s=60)
    return eid


async def test_configuration_is_validated_per_tenant(api_engine, p3):
    for change in (dict(base_origin="http://evil:8000"), dict(secret_refs={"bearer": "NOT_GRANTED"}), dict(allowed_methods=["DELETE"]), dict(connector="order_management@9")):
        with pytest.raises(C.ConfigRejected):
            await C.create(api_engine, "ta", "oms2", actor="t", **{**OMS, **change})
    with pytest.raises(C.ConfigRejected, match="not granted"):              # tb has no grant for the secret, even though ta does
        await C.create(api_engine, "tb", "oms", actor="t", **OMS)


async def test_connections_are_tenant_scoped(api_engine, p3):
    assert {c["name"] for c in await C.list_all(api_engine, "tb")} == {"crm", "portal"}
    assert await C.set_status(api_engine, "tb", "oms", "disabled", actor="t") is None
    with pytest.raises(PilotError) as e:
        await C.info(api_engine, "tb", "oms")
    assert e.value.category == EC.POLICY_BLOCKED


async def test_credential_values_never_stored_or_listed(api_engine, p3):
    listed = str(await C.list_all(api_engine, "ta"))
    assert "OMS_TOKEN" in listed and "Bearer" not in listed


async def test_pinning_disable_and_change_stop_an_execution(api_engine, worker_engine, p3):
    eid = await claim(api_engine, worker_engine, p3, "pin-test-0001")
    info = await C.for_step(worker_engine, "ta", eid, step("fetch_order"))
    assert info.base_origin == "http://oms:8000" and info.version >= 1
    await C.set_status(api_engine, "ta", "oms", "disabled", actor="t")
    with pytest.raises(PilotError) as e:
        await C.for_step(worker_engine, "ta", eid, step("fetch_order"))
    assert e.value.category == EC.POLICY_BLOCKED and "disabled" in e.value.message
    await C.set_status(api_engine, "ta", "oms", "active", actor="t")       # every change is a new connection version
    with pytest.raises(PilotError, match="changed"):
        await C.for_step(worker_engine, "ta", eid, step("fetch_order"))
    fresh = await claim(api_engine, worker_engine, p3, "pin-test-0002")
    assert (await C.for_step(worker_engine, "ta", fresh, step("fetch_order"))).version > info.version


async def test_connector_bounds_steps_at_run_time(api_engine, worker_engine, p3):
    eid = await claim(api_engine, worker_engine, p3, "bounds-test-01")
    bad = step("fetch_order").model_copy(update={"path": "/admin/reset"})
    with pytest.raises(PilotError, match="not an operation"):
        await C.for_step(worker_engine, "ta", eid, bad)


async def test_worker_role_cannot_widen_its_own_destinations(worker_engine, p3):
    from sqlalchemy.exc import ProgrammingError
    for sql in ("INSERT INTO approved_origins VALUES ('ta','http://evil:1')", "UPDATE connections SET base_origin='http://evil:1'", "INSERT INTO secret_grants VALUES ('tb','OMS_TOKEN')"):
        with pytest.raises(ProgrammingError):
            async with worker_engine.begin() as c:
                await c.execute(text(sql))
