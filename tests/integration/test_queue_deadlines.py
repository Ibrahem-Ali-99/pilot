"""Waiting for a free worker is not execution time (found in Phase 6 load testing: queued jobs failed without ever running)."""
import pytest
from sqlalchemy import text

from pilot.core.errors import StaleLeaseError  # noqa: F401
from pilot.exceptions.service import OPTIONS, categorize
from pilot.execution.coordinator import Coordinator
from pilot.execution.states import ExecState
from pilot.workflows.models import fingerprint
from test_queue_blocking import LEASE, die, nothing_left  # noqa: F401  (autouse: start from an empty queue)

pytestmark = pytest.mark.asyncio

EXEC_S, QUEUE_S = 60, 3600


@pytest.fixture
def api(api_engine): return Coordinator(api_engine)


@pytest.fixture
def co(worker_engine): return Coordinator(worker_engine, lease_seconds=LEASE)


async def submit(api, seeded, uniq, *, bk=None):
    inp, key = {"customer_id": "SRC-1001"}, uniq("qd")
    eid, _ = await api.submit(tenant_id="ta", workflow_version_id=seeded["ta"]["id"], workflow_id="register_customer", input=inp, input_fingerprint=fingerprint(inp),
                              idempotency_key=key, business_key=bk or key, deadline_s=EXEC_S)
    return eid


async def age(owner_engine, eid, seconds: int):
    """As if everything about this execution had happened `seconds` earlier."""
    async with owner_engine.begin() as c:
        await c.execute(text("""UPDATE executions SET created_at=created_at - make_interval(secs => :s), next_run_at=next_run_at - make_interval(secs => :s),
              deadline_at=deadline_at - make_interval(secs => :s) WHERE id=CAST(:e AS uuid)"""), dict(e=eid, s=seconds))


async def row(owner_engine, eid):
    async with owner_engine.connect() as c:
        return (await c.execute(text("""SELECT state, error_category, error_message, claim_count, business_key, finished_at,
              EXTRACT(EPOCH FROM (deadline_at - now()))::float AS left_s FROM executions WHERE id=CAST(:e AS uuid)"""), dict(e=eid))).one()


async def test_time_spent_queued_does_not_use_up_execution_time(api, co, owner_engine, seeded, uniq):
    eid = await submit(api, seeded, uniq)
    await age(owner_engine, eid, 5 * EXEC_S)
    cl = await co.claim("w1")
    assert cl and cl.execution_id == eid
    assert EXEC_S - 5 < (await row(owner_engine, eid)).left_s <= EXEC_S


async def test_a_job_queued_past_the_queue_limit_fails_with_a_clear_reason_and_the_queue_moves(api, co, owner_engine, seeded, uniq):
    old = await submit(api, seeded, uniq); fresh = await submit(api, seeded, uniq)
    await age(owner_engine, old, QUEUE_S + 5)
    assert (await co.claim("w1")).execution_id == fresh
    r = await row(owner_engine, old)
    assert (r.state, r.error_category, r.claim_count) == ("FAILED", "QUEUE_EXPIRED", 0) and r.finished_at
    assert "queue" in r.error_message and "nothing was" in r.error_message and "submit again" in r.error_message
    async with owner_engine.connect() as c:
        assert (await c.execute(text("SELECT count(*) FROM operation_intents WHERE execution_id=CAST(:e AS uuid)"), dict(e=old))).scalar_one() == 0
    category = categorize(r.state, r.error_category, [], [], False)
    assert "resume" in OPTIONS[category]                                        # the inbox can submit it again


async def test_an_expired_record_can_be_submitted_again(api, co, owner_engine, seeded, uniq):
    old = await submit(api, seeded, uniq, bk="Q-" + uniq())
    await age(owner_engine, old, QUEUE_S + 5)
    assert await co.claim("w1") is None
    again = await submit(api, seeded, uniq, bk=(await row(owner_engine, old)).business_key)
    assert (await co.claim("w1")).execution_id == again


async def test_a_started_execution_is_never_expired_by_the_queue_and_its_backoff_still_counts(api, co, owner_engine, seeded, uniq):
    eid = await submit(api, seeded, uniq)
    cl = await co.claim("w1")
    await co.transition(cl, ExecState.RETRY_WAIT, event_type="TEST", retry_in_s=0)
    await age(owner_engine, eid, QUEUE_S + 5)
    async with owner_engine.begin() as c:            # 40 s of the 60 had been used when it was due again; the rest is waiting
        await c.execute(text("UPDATE executions SET deadline_at = next_run_at + interval '20 s' WHERE id=CAST(:e AS uuid)"), dict(e=eid))
    assert (await co.claim("w2")).execution_id == eid
    assert 15 < (await row(owner_engine, eid)).left_s <= 20


async def test_taking_over_from_a_dead_worker_grants_no_extra_time(api, co, owner_engine, seeded, uniq):
    eid = await submit(api, seeded, uniq)
    await co.claim("dead"); await die()
    async with owner_engine.begin() as c:
        await c.execute(text("UPDATE executions SET next_run_at = now() - interval '500 s', deadline_at = now() + interval '10 s' WHERE id=CAST(:e AS uuid)"), dict(e=eid))
    assert (await co.claim("w2")).execution_id == eid
    assert (await row(owner_engine, eid)).left_s <= 10
