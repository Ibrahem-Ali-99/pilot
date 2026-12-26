"""Real PostgreSQL (isolated pilot_migtest DB, least-privilege roles). No mocks."""
import asyncio, uuid
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from pilot.core.errors import IllegalTransition, StaleLeaseError
from pilot.execution.coordinator import Coordinator
from pilot.execution.states import ExecState, IntentState
from pilot.workflows.models import fingerprint

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _api(api_engine):
    API['co'] = Coordinator(api_engine)


API = {}


async def submit(co, seeded, tenant="ta", key=None, bk=None, inp=None):
    inp = inp or {"customer_id": "SRC-1001"}
    return await API["co"].submit(tenant_id=tenant, workflow_version_id=seeded[tenant]["id"], workflow_id="register_customer", input=inp, input_fingerprint=fingerprint(inp),
                           idempotency_key=key or uuid.uuid4().hex, business_key=bk or uuid.uuid4().hex, deadline_s=60)


async def drain(co, w="w-drain"):
    while (cl := await co.claim(w)):
        await co.transition(cl, ExecState.FAILED, event_type="TEST_DRAIN")


async def test_migrations_applied_and_roles_least_privilege(worker_engine, api_engine, seeded):
    async with worker_engine.connect() as c:
        with pytest.raises(DBAPIError): await c.execute(text("INSERT INTO tenants (id,name) VALUES ('evil','evil')"))
    async with worker_engine.connect() as c:
        with pytest.raises(DBAPIError): await c.execute(text("SELECT key_sha256 FROM api_identities"))
    async with api_engine.connect() as c:
        with pytest.raises(DBAPIError): await c.execute(text("UPDATE executions SET fencing_token=999"))


async def test_published_version_is_immutable(owner_engine, seeded):
    vid = seeded["ta"]["id"]
    async with owner_engine.connect() as c:
        with pytest.raises(DBAPIError, match="immutable"): await c.execute(text("UPDATE workflow_versions SET definition='{}'::jsonb WHERE id=:i"), dict(i=vid))
    async with owner_engine.connect() as c:
        with pytest.raises(DBAPIError, match="immutable"): await c.execute(text("DELETE FROM workflow_versions WHERE id=:i"), dict(i=vid))


async def test_events_are_append_only(owner_engine, worker_engine, seeded):
    co = Coordinator(worker_engine); 
    async with owner_engine.begin() as c: pass
    eid, _ = await submit(co, seeded)
    async with owner_engine.connect() as c:
        with pytest.raises(DBAPIError, match="append-only"): await c.execute(text("DELETE FROM execution_events WHERE execution_id=:e"), dict(e=eid))


async def test_idempotent_submission_and_conflict(worker_engine, seeded, uniq):
    co = Coordinator(worker_engine); k = uniq()
    e1, c1 = await submit(co, seeded, key=k); e2, c2 = await submit(co, seeded, key=k)
    assert e1 == e2 and c1 and not c2
    with pytest.raises(ValueError, match="IDEMPOTENCY_CONFLICT"): await submit(co, seeded, key=k, inp={"customer_id": "SRC-1002"})
    # same key in another tenant is independent
    e3, c3 = await submit(co, seeded, tenant="tb", key=k); assert c3 and e3 != e1


async def test_illegal_transitions_rejected(worker_engine, seeded, uniq):
    co = Coordinator(worker_engine); await drain(co)
    eid, _ = await submit(co, seeded); cl = await co.claim("w1")
    assert cl.execution_id == eid
    with pytest.raises(IllegalTransition): await co.transition(cl, ExecState.PENDING, event_type="X")
    await co.transition(cl, ExecState.SUCCEEDED, event_type="DONE")
    with pytest.raises(StaleLeaseError): await co.transition(cl, ExecState.FAILED, event_type="X")   # terminal + no longer owner


async def test_concurrent_claims_never_double_own(worker_engine, seeded, uniq):
    co = Coordinator(worker_engine); await drain(co)
    ids = {(await submit(co, seeded))[0] for _ in range(12)}
    results = await asyncio.gather(*[co.claim(f"w{i}") for i in range(30)])
    got = [r for r in results if r]
    assert len(got) == 12 and {r.execution_id for r in got} == ids            # every execution claimed exactly once
    assert len({r.execution_id for r in got}) == len(got)
    for r in got: await co.transition(r, ExecState.FAILED, event_type="TEST")


async def test_lease_expiry_takeover_and_stale_worker_rejected(worker_engine, seeded):
    co = Coordinator(worker_engine, lease_seconds=1.0); await drain(co)
    eid, _ = await submit(co, seeded); a = await co.claim("A")
    assert await co.claim("B") is None                                  # valid lease: no takeover
    await asyncio.sleep(1.4)
    b = await co.claim("B")
    assert b and b.execution_id == eid and b.fencing_token == a.fencing_token + 1 and b.state_before == "RUNNING"
    for op in (lambda: co.heartbeat(a), lambda: co.begin_attempt(a, "fetch_customer"), lambda: co.transition(a, ExecState.SUCCEEDED, event_type="X"),
               lambda: co.record_step(a, "s", "SUCCEEDED", {}, "E")):
        with pytest.raises(StaleLeaseError): await op()
    assert await co.heartbeat(b) is False
    await co.transition(b, ExecState.FAILED, event_type="TEST")


async def test_heartbeat_extends_lease(worker_engine, seeded):
    co = Coordinator(worker_engine, lease_seconds=1.2); await drain(co)
    await submit(co, seeded); a = await co.claim("A")
    for _ in range(4):
        await asyncio.sleep(0.6); await co.heartbeat(a)
    assert await co.claim("B") is None
    await co.transition(a, ExecState.FAILED, event_type="TEST")


async def test_checkpoint_recovery_after_takeover(worker_engine, seeded):
    co = Coordinator(worker_engine, lease_seconds=1.0); await drain(co)
    await submit(co, seeded); a = await co.claim("A")
    aid, n = await co.begin_attempt(a, "fetch_customer")
    await co.finish_attempt(a, "fetch_customer", aid, state="SUCCEEDED", step_state="SUCCEEDED", output={"customer": {"x": 1}})
    await co.begin_attempt(a, "validate_customer")                            # in progress when A "dies"
    await asyncio.sleep(1.3); b = await co.claim("B")
    cp = await co.load_checkpoints(b)
    assert cp["fetch_customer"]["state"] == "SUCCEEDED" and cp["fetch_customer"]["output"] == {"customer": {"x": 1}}
    assert cp["validate_customer"]["state"] == "RUNNING"
    async with worker_engine.connect() as c:
        st = (await c.execute(text("SELECT state FROM step_attempts WHERE execution_id=:e AND step_id='validate_customer'"), dict(e=b.execution_id))).scalar_one()
    assert st == "ABANDONED"
    await co.transition(b, ExecState.FAILED, event_type="TEST")


async def test_business_object_serialization(worker_engine, seeded):
    co = Coordinator(worker_engine); await drain(co)
    e1, _ = await submit(co, seeded, bk="OBJ-1"); e2, _ = await submit(co, seeded, bk="OBJ-1")
    a = await co.claim("A"); assert a.execution_id == e1
    assert await co.claim("B") is None                                         # same logical object held by e1
    await co.transition(a, ExecState.RETRY_WAIT, event_type="RETRY", retry_in_s=30)
    assert await co.claim("B") is None                                         # still held while in RETRY_WAIT
    await API['co'].cancel("ta", e1, requested_by="t")
    b = await co.claim("B"); assert b and b.execution_id == e2
    await co.transition(b, ExecState.FAILED, event_type="TEST")


async def test_retry_wait_timing_is_respected(worker_engine, seeded):
    co = Coordinator(worker_engine); await drain(co)
    await submit(co, seeded); a = await co.claim("A")
    await co.transition(a, ExecState.RETRY_WAIT, event_type="RETRY", retry_in_s=1.0)
    assert await co.claim("B") is None
    await asyncio.sleep(1.3); b = await co.claim("B"); assert b and b.state_before == "RETRY_WAIT"
    await co.transition(b, ExecState.FAILED, event_type="TEST")


async def test_cancellation_idle_and_running(worker_engine, seeded):
    co = Coordinator(worker_engine); await drain(co)
    e1, _ = await submit(co, seeded); assert await API['co'].cancel("ta", e1, requested_by="t") == "CANCELLED"
    assert await co.claim("A") is None
    e2, _ = await submit(co, seeded); a = await co.claim("A")
    assert await API['co'].cancel("ta", e2, requested_by="t") == "RUNNING"
    assert await co.heartbeat(a) is True
    await co.transition(a, ExecState.CANCELLED, event_type="EXECUTION_CANCELLED")
    assert await API['co'].cancel("tb", e2, requested_by="t") is None                 # other tenant cannot see it


async def test_events_have_dense_sequence_and_version(worker_engine, seeded):
    co = Coordinator(worker_engine); await drain(co)
    eid, _ = await submit(co, seeded); a = await co.claim("A"); await co.transition(a, ExecState.SUCCEEDED, event_type="DONE")
    async with worker_engine.connect() as c:
        rows = (await c.execute(text("SELECT seq,event_type,workflow_version_id::text v,tenant_id FROM execution_events WHERE execution_id=:e ORDER BY seq"), dict(e=eid))).all()
    assert [r.seq for r in rows] == list(range(1, len(rows) + 1)) and rows[-1].event_type == "DONE"
    assert all(r.v == seeded["ta"]["id"] and r.tenant_id == "ta" for r in rows)


async def test_intent_state_machine_and_dedupe(worker_engine, seeded):
    co = Coordinator(worker_engine); await drain(co)
    eid, _ = await submit(co, seeded); a = await co.claim("A")
    i = await co.ensure_intent(a, step_id="register", connection="portal", mutation="register_customer", fingerprint="f1", idempotency_key="idem-1", business_key="SRC-1001")
    i2 = await co.ensure_intent(a, step_id="register", connection="portal", mutation="register_customer", fingerprint="f1", idempotency_key="idem-1", business_key="SRC-1001")
    assert i["id"] == i2["id"] and i["state"] == "PLANNED"
    await co.set_intent_state(a, i["id"], IntentState.IN_FLIGHT)
    with pytest.raises(IllegalTransition): await co.set_intent_state(a, i["id"], IntentState.PLANNED)
    await co.set_intent_state(a, i["id"], IntentState.UNCERTAIN)
    await co.add_reconciliation(a, i["id"], "COMMITTED", {"registration_id": "REG-000001"})
    await co.set_intent_state(a, i["id"], IntentState.COMMITTED_VERIFIED, verification={"ok": True})
    with pytest.raises(IllegalTransition): await co.set_intent_state(a, i["id"], IntentState.IN_FLIGHT)   # committed is final
    await co.transition(a, ExecState.FAILED, event_type="TEST")


async def test_tenant_scoping_enforced_by_schema(owner_engine, worker_engine, seeded):
    co = Coordinator(worker_engine)
    # execution bound to tenant ta cannot point at tenant tb's workflow version
    with pytest.raises(IntegrityError):
        async with owner_engine.begin() as c:
            await c.execute(text("""INSERT INTO executions (tenant_id,workflow_id,workflow_version_id,state,input,input_fingerprint,idempotency_key,business_key)
              VALUES ('ta','register_customer',:v,'PENDING','{}','f',:k,'b')"""), dict(v=seeded["tb"]["id"], k=uuid.uuid4().hex))
