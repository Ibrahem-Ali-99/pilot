"""One tax identity, one supplier: the claim against real PostgreSQL with the worker's database role."""
import asyncio

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from pilot.execution.coordinator import Coordinator
from pilot.execution.states import IntentState


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def nothing_left_claimable(owner_engine):
    async with owner_engine.begin() as c:
        await c.execute(text("UPDATE executions SET state='CANCELLED', cancel_requested=true, finished_at=now() WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELLED')"))


async def running(api_engine, worker_engine, seeded, uniq, bk):
    api, worker = Coordinator(api_engine), Coordinator(worker_engine)
    key = uniq("claim")
    eid, _ = await api.submit(tenant_id="ta", workflow_version_id=seeded["ta"]["id"], workflow_id="register_customer", input={"customer_id": "SRC-0001"}, input_fingerprint=key,
                              idempotency_key=key, business_key=bk, deadline_s=300, submitted_by="user:test")
    cl = await worker.claim("w-test")
    assert cl is not None and cl.execution_id == eid
    return worker, cl


async def finish(owner_engine, cl):
    async with owner_engine.begin() as c:
        await c.execute(text("UPDATE executions SET state='FAILED', finished_at=now() WHERE id=CAST(:e AS uuid)"), dict(e=cl.execution_id))


async def test_a_second_supplier_with_the_same_identity_is_refused_while_the_first_is_running(api_engine, worker_engine, seeded, uniq):
    identity, first, second = uniq("PT:id"), uniq("SUP-A"), uniq("SUP-B")
    w1, c1 = await running(api_engine, worker_engine, seeded, uniq, first)
    assert await w1.claim_identity(c1, identity, first) is None
    assert await w1.claim_identity(c1, identity, first) is None                  # asking again changes nothing
    w2, c2 = await running(api_engine, worker_engine, seeded, uniq, second)
    assert await w2.claim_identity(c2, identity, second) == first


async def test_a_holder_that_wrote_nothing_gives_the_identity_up_and_one_that_wrote_keeps_it(api_engine, worker_engine, owner_engine, seeded, uniq):
    for wrote, expected_holder in ((False, False), (True, True)):
        identity, first, second = uniq("PT:id"), uniq("SUP-A"), uniq("SUP-B")
        w1, c1 = await running(api_engine, worker_engine, seeded, uniq, first)
        assert await w1.claim_identity(c1, identity, first) is None
        if wrote:
            intent = await w1.ensure_intent(c1, step_id="update_crm", connection="crm", mutation="api.request:update_crm", fingerprint="fp", idempotency_key=None, business_key=first)
            await w1.set_intent_state(c1, intent["id"], IntentState.IN_FLIGHT, step_id="update_crm")
        await finish(owner_engine, c1)
        w2, c2 = await running(api_engine, worker_engine, seeded, uniq, second)
        assert await w2.claim_identity(c2, identity, second) == (first if expected_holder else None)
        await finish(owner_engine, c2)


INTENT = dict(step_id="update_crm", connection="crm", mutation="api.request:update_crm", fingerprint="fp", idempotency_key=None)


async def end(owner_engine, cl, state):
    async with owner_engine.begin() as c:
        await c.execute(text("UPDATE executions SET state=:s, finished_at=CASE WHEN :s IN ('SUCCEEDED','FAILED','CANCELLED') THEN now() END WHERE id=CAST(:e AS uuid)"),
                        dict(s=state, e=cl.execution_id))


async def holder_then_other(api_engine, worker_engine, owner_engine, seeded, uniq, *, end_state, intent_state, error=None):
    """The first supplier claims, maybe writes, and its execution ends (or parks) in `end_state`; then a second supplier asks."""
    identity, first, second = uniq("PT:id"), uniq("SUP-A"), uniq("SUP-B")
    w1, c1 = await running(api_engine, worker_engine, seeded, uniq, first)
    assert await w1.claim_identity(c1, identity, first) is None
    if intent_state:
        intent = await w1.ensure_intent(c1, business_key=first, **INTENT)
        await w1.set_intent_state(c1, intent["id"], IntentState.IN_FLIGHT, step_id="update_crm")
        if intent_state is not IntentState.IN_FLIGHT: await w1.set_intent_state(c1, intent["id"], intent_state, step_id="update_crm")
    await end(owner_engine, c1, end_state)
    if error:
        async with owner_engine.begin() as c:
            await c.execute(text("UPDATE executions SET error_category=:x WHERE id=CAST(:e AS uuid)"), dict(x=error, e=c1.execution_id))
    w2, c2 = await running_beside(api_engine, worker_engine, seeded, uniq, second)
    got = await w2.claim_identity(c2, identity, second)
    await end(owner_engine, c2, "CANCELLED")
    return got == first


async def running_beside(api_engine, worker_engine, seeded, uniq, bk, tenant="ta"):
    """A second execution while another one is parked in a state a worker does not claim."""
    api, worker = Coordinator(api_engine), Coordinator(worker_engine)
    key = uniq("claim")
    eid, _ = await api.submit(tenant_id=tenant, workflow_version_id=seeded[tenant]["id"], workflow_id="register_customer", input={"customer_id": "SRC-0001"}, input_fingerprint=key,
                              idempotency_key=key, business_key=bk, deadline_s=300, submitted_by="user:test")
    cl = await worker.claim("w-test")
    assert cl is not None and cl.execution_id == eid, "claimed another execution"
    return worker, cl


@pytest.mark.parametrize("end_state,intent_state,error", [
    ("FAILED", None, "VALIDATION"), ("FAILED", None, "APPROVAL_REJECTED"), ("FAILED", None, "APPROVAL_EXPIRED"), ("CANCELLED", None, None), ("FAILED", None, "INTERNAL"),
    ("FAILED", IntentState.NOT_EXECUTED, "TRANSIENT"), ("FAILED", IntentState.REJECTED, "REJECTED"), ("CANCELLED", IntentState.NOT_EXECUTED, None)])
async def test_a_holder_that_ends_without_writing_does_not_block_another_supplier(api_engine, worker_engine, owner_engine, seeded, uniq, end_state, intent_state, error):
    assert not await holder_then_other(api_engine, worker_engine, owner_engine, seeded, uniq, end_state=end_state, intent_state=intent_state, error=error)


@pytest.mark.parametrize("end_state,intent_state", [
    ("RECONCILIATION_REQUIRED", IntentState.UNCERTAIN),             # outcome unknown, waiting for a person
    ("FAILED", IntentState.UNCERTAIN), ("FAILED", IntentState.IN_FLIGHT), ("CANCELLED", IntentState.IN_FLIGHT),       # ended without ever finding out
    ("FAILED", IntentState.COMMITTED_VERIFIED),                     # the record exists in the target
    ("AWAITING_APPROVAL", None), ("RUNNING", None)])               # still going
async def test_an_unfinished_uncertain_or_written_holder_keeps_the_identity(api_engine, worker_engine, owner_engine, seeded, uniq, end_state, intent_state):
    assert await holder_then_other(api_engine, worker_engine, owner_engine, seeded, uniq, end_state=end_state, intent_state=intent_state)


async def test_the_same_supplier_never_blocks_itself_on_retry_resume_or_resubmission(api_engine, worker_engine, owner_engine, seeded, uniq):
    identity, first = uniq("PT:id"), uniq("SUP-A")
    w1, c1 = await running(api_engine, worker_engine, seeded, uniq, first)
    assert await w1.claim_identity(c1, identity, first) is None
    intent = await w1.ensure_intent(c1, business_key=first, **INTENT)
    await w1.set_intent_state(c1, intent["id"], IntentState.IN_FLIGHT, step_id="update_crm")
    assert await w1.claim_identity(c1, identity, first) is None                  # the same execution after a restart
    await end(owner_engine, c1, "FAILED")                                       # it may have written; a person submits it again
    w2, c2 = await running_beside(api_engine, worker_engine, seeded, uniq, first)
    assert await w2.claim_identity(c2, identity, first) is None                  # a new submission for the same supplier
    await end(owner_engine, c2, "CANCELLED")


async def test_two_suppliers_claiming_at_the_same_moment_get_one_winner(api_engine, worker_engine, seeded, uniq):
    identity = uniq("PT:id")
    runs = [await running_beside(api_engine, worker_engine, seeded, uniq, uniq(f"SUP-{x}")) for x in "AB"]
    async with worker_engine.connect() as c:
        keys = {cl.execution_id: (await c.execute(text("SELECT business_key FROM executions WHERE id=CAST(:e AS uuid)"), dict(e=cl.execution_id))).scalar_one() for _, cl in runs}
    got = await asyncio.gather(*(w.claim_identity(cl, identity, keys[cl.execution_id]) for w, cl in runs))
    assert sorted(g is None for g in got) == [False, True]


async def test_one_tenants_claim_neither_blocks_nor_is_shown_to_another(api_engine, worker_engine, owner_engine, seeded, uniq):
    identity, a, b = uniq("PT:id"), uniq("SUP-A"), uniq("SUP-B")
    w1, c1 = await running_beside(api_engine, worker_engine, seeded, uniq, a, "ta")
    assert await w1.claim_identity(c1, identity, a) is None
    w2, c2 = await running_beside(api_engine, worker_engine, seeded, uniq, b, "tb")
    assert await w2.claim_identity(c2, identity, b) is None                      # no conflict, so nothing about ta is returned
    async with owner_engine.connect() as c:
        rows = (await c.execute(text("SELECT tenant_id, business_key FROM identity_claims WHERE identity_key=:k ORDER BY tenant_id"), dict(k=identity))).all()
    assert [tuple(r) for r in rows] == [("ta", a), ("tb", b)]


async def test_the_api_role_cannot_read_claims(api_engine, owner_engine):
    with pytest.raises(DBAPIError):
        async with api_engine.connect() as c:
            await c.execute(text("SELECT * FROM identity_claims"))
