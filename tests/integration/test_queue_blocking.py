"""One abandoned or broken execution must never stop the queue (found in Phase 6: it stopped all processing for every tenant)."""
import asyncio
from contextlib import asynccontextmanager

import pytest
import pytest_asyncio
from sqlalchemy import text

from pilot.approvals import service as A
from pilot.core.errors import StaleLeaseError
from pilot.exceptions import service as X
from pilot.execution.coordinator import Coordinator
from pilot.execution.states import ExecState, IntentState
from test_phase4_oversight import pause
from pilot.workflows.models import fingerprint

pytestmark = pytest.mark.asyncio

LEASE = 0.5


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def nothing_left(owner_engine):
    async with owner_engine.begin() as c:
        await c.execute(text("UPDATE executions SET state='CANCELLED', cancel_requested=true, finished_at=now() WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELLED')"))


@pytest.fixture
def api(api_engine): return Coordinator(api_engine)


@pytest.fixture
def co(worker_engine): return Coordinator(worker_engine, lease_seconds=LEASE)


async def submit(api, seeded, uniq, *, bk=None, tenant="ta"):
    inp, key = {"customer_id": "SRC-1001"}, uniq("q")
    eid, _ = await api.submit(tenant_id=tenant, workflow_version_id=seeded[tenant]["id"], workflow_id="register_customer", input=inp, input_fingerprint=fingerprint(inp),
                              idempotency_key=key, business_key=bk or key, deadline_s=600)
    return eid


async def die() -> None:
    await asyncio.sleep(LEASE + 0.3)                                            # the owner is gone and its lease has run out


async def intent(co, cl, state: IntentState):
    it = await co.ensure_intent(cl, step_id="update_crm", connection="crm", mutation="api.request:update_crm", fingerprint="fp", idempotency_key=None, business_key=cl.business_key)
    for to in ([IntentState.IN_FLIGHT] + ([] if state == IntentState.IN_FLIGHT else [state])):
        await co.set_intent_state(cl, it["id"], to)


async def row(owner_engine, eid):
    async with owner_engine.connect() as c:
        return (await c.execute(text("SELECT state, cancel_requested, claim_count FROM executions WHERE id=CAST(:e AS uuid)"), dict(e=eid))).one()


async def claimed(co, worker="w2") -> list[str]:
    """Everything a healthy worker gets from the queue, finishing each one."""
    out = []
    while cl := await co.claim(worker):
        out.append(cl.execution_id)
        await co.transition(cl, ExecState.SUCCEEDED, event_type="TEST")
    return out


@pytest.mark.parametrize("cancel_first", [True, False], ids=["cancel before the worker dies", "cancel after it dies"])
async def test_abandoned_cancelled_execution_is_closed_and_frees_its_record(api, co, owner_engine, seeded, uniq, cancel_first):
    stuck = await submit(api, seeded, uniq, bk="SAME-" + uniq()); cl = await co.claim("dead")
    behind = await submit(api, seeded, uniq, bk=cl.business_key)
    if cancel_first: await api.cancel("ta", stuck, requested_by="t"); await die()
    else: await die(); await api.cancel("ta", stuck, requested_by="t")
    assert await claimed(co) == [behind]
    assert (await row(owner_engine, stuck)).state == "CANCELLED"
    with pytest.raises(StaleLeaseError): await co.transition(cl, ExecState.SUCCEEDED, event_type="STALE")


@pytest.mark.parametrize("state", [IntentState.IN_FLIGHT, IntentState.UNCERTAIN, IntentState.COMMITTED_VERIFIED])
async def test_abandoned_cancelled_execution_that_may_have_written_goes_to_review_and_never_runs_again(api, co, owner_engine, seeded, uniq, state):
    stuck = await submit(api, seeded, uniq, bk="W-" + uniq()); cl = await co.claim("dead")
    await intent(co, cl, state)
    behind_same = await submit(api, seeded, uniq, bk=cl.business_key)
    other = await submit(api, seeded, uniq)
    await api.cancel("ta", stuck, requested_by="t"); await die()
    assert await claimed(co) == [other]                                          # the same record stays held, everything else moves
    assert (await row(owner_engine, stuck)).state == "RECONCILIATION_REQUIRED"
    assert (await row(owner_engine, behind_same)).state == "PENDING"
    assert await api.resume_after_reconciliation("ta", stuck, operator="t")      # an operator resume must not strand it either
    assert await claimed(co) == []
    assert (await row(owner_engine, stuck)).state == "RECONCILIATION_REQUIRED"
    assert await api.cancel("ta", stuck, requested_by="t") == "CANCELLED"        # the way out
    assert await claimed(co) == [behind_same]


async def test_several_stuck_rows_and_another_tenant_behind_them(api, co, owner_engine, seeded, uniq):
    stuck, held = [], []
    for _ in range(3):
        stuck.append(await submit(api, seeded, uniq, bk="M-" + uniq())); cl = await co.claim("dead"); held.append(cl.business_key)
    behind = [await submit(api, seeded, uniq, bk=bk) for bk in held]
    theirs = await submit(api, seeded, uniq, tenant="tb", bk=held[0])
    for e in stuck: await api.cancel("ta", e, requested_by="t")
    await die()
    assert sorted(await claimed(co)) == sorted(behind + [theirs])
    assert [(await row(owner_engine, e)).state for e in stuck] == ["CANCELLED"] * 3


async def test_two_workers_claiming_at_once_close_each_row_once_and_share_the_rest(api, co, owner_engine, seeded, uniq):
    stuck = await submit(api, seeded, uniq, bk="C-" + uniq()); cl = await co.claim("dead")
    queued = [await submit(api, seeded, uniq, bk=cl.business_key)] + [await submit(api, seeded, uniq) for _ in range(5)]
    await api.cancel("ta", stuck, requested_by="t"); await die()
    a, b = await asyncio.gather(claimed(co, "A"), claimed(co, "B"))
    a, b = a + await claimed(co, "A"), b
    assert sorted(a + b) == sorted(queued)
    async with owner_engine.connect() as c:
        closes = (await c.execute(text("SELECT count(*) FROM execution_events WHERE execution_id=CAST(:e AS uuid) AND event_type='EXECUTION_CANCELLED'"), dict(e=stuck))).scalar_one()
    assert closes == 1


async def test_abandoned_execution_behind_in_the_queue_is_taken_over_first(api, co, owner_engine, seeded, uniq):
    """No cancel: a dead owner's row sorting after a newer request for the same record must not end the whole claim."""
    first = await submit(api, seeded, uniq, bk="T-" + uniq()); cl = await co.claim("dead")
    second = await submit(api, seeded, uniq, bk=cl.business_key)
    async with owner_engine.begin() as c:
        await c.execute(text("UPDATE executions SET next_run_at = now() + interval '1 hour' WHERE id=CAST(:e AS uuid)"), dict(e=first))
    await die()
    assert await claimed(co) == [first, second]


@pytest.mark.parametrize("state", ["RETRY_WAIT", "AWAITING_APPROVAL"])
async def test_cancel_flag_never_strands_a_waiting_execution(api, co, owner_engine, seeded, uniq, state):
    stuck = await submit(api, seeded, uniq, bk="F-" + uniq()); cl = await co.claim("w1")
    await api.cancel("ta", stuck, requested_by="t")                              # arrives while running ...
    async with owner_engine.begin() as c:                                        # ... and the owner releases it without honouring it
        await c.execute(text("UPDATE executions SET state=:s, lease_owner=NULL, lease_expires_at=NULL, next_run_at=now()+interval '1 hour' WHERE id=CAST(:e AS uuid)"), dict(s=state, e=stuck))
    behind = await submit(api, seeded, uniq, bk=cl.business_key)
    assert await claimed(co) == [behind]
    assert (await row(owner_engine, stuck)).state == "CANCELLED"


@asynccontextmanager
async def poisoned(owner_engine, table: str, event: str, condition: str):
    """Make writes to one row fail, whatever the cause would be in real life."""
    async with owner_engine.begin() as c:
        await c.execute(text("CREATE OR REPLACE FUNCTION test_poison() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'poisoned row'; END $$"))
        await c.execute(text(f"CREATE TRIGGER test_poison BEFORE {event} ON {table} FOR EACH ROW WHEN ({condition}) EXECUTE FUNCTION test_poison()"))
    try: yield
    finally:
        async with owner_engine.begin() as c: await c.execute(text(f"DROP TRIGGER test_poison ON {table}"))


async def test_one_unclaimable_execution_does_not_block_the_others(api, co, owner_engine, seeded, uniq):
    bad = await submit(api, seeded, uniq, bk="POISON-" + uniq())
    good = await submit(api, seeded, uniq); theirs = await submit(api, seeded, uniq, tenant="tb")
    async with poisoned(owner_engine, "executions", "UPDATE", "OLD.business_key LIKE 'POISON-%' AND NEW.state = 'RUNNING'"):
        assert sorted(await claimed(co)) == sorted([good, theirs])
    assert (await row(owner_engine, bad)).state == "PENDING"


async def test_one_broken_approval_does_not_stop_the_others_from_expiring(api_engine, worker_engine, owner_engine, seeded, uniq):
    _, first, a1, _ = await pause(api_engine, worker_engine, seeded, uniq, ttl=1)
    _, second, a2, _ = await pause(api_engine, worker_engine, seeded, uniq, ttl=1)
    await asyncio.sleep(1.3)
    async with poisoned(owner_engine, "approvals", "UPDATE", f"OLD.id = '{a1}'"):
        await A.sweep(api_engine)
    assert (await row(owner_engine, second)).state == "FAILED"
    assert (await row(owner_engine, first)).state == "AWAITING_APPROVAL"


async def test_one_broken_failure_does_not_stop_other_exceptions_being_recorded(api, co, api_engine, owner_engine, seeded, uniq):
    ids = []
    for _ in range(2):
        ids.append(await submit(api, seeded, uniq))
        await co.transition(await co.claim("w1"), ExecState.FAILED, event_type="TEST", error_category="INTERNAL")
    async with poisoned(owner_engine, "exceptions", "INSERT", f"NEW.execution_id = '{ids[0]}'"):
        await X.sync(api_engine)
    async with owner_engine.connect() as c:
        have = {r[0] for r in await c.execute(text("SELECT execution_id::text FROM exceptions WHERE execution_id = ANY(CAST(:i AS uuid[]))"), dict(i=ids))}
    assert have == {ids[1]}


async def test_an_execution_claimed_too_often_is_ended_without_being_loaded(api, co, owner_engine, seeded, uniq):
    """A row whose definition cannot be loaded never reaches the runner, so the claim limit is enforced before loading."""
    plain = await submit(api, seeded, uniq); a = await co.claim("w1")
    await co.abandon(a, "re-claimed too often")
    wrote = await submit(api, seeded, uniq); b = await co.claim("w1"); await intent(co, b, IntentState.IN_FLIGHT)
    await co.abandon(b, "re-claimed too often")
    assert (await row(owner_engine, plain)).state == "FAILED" and (await row(owner_engine, wrote)).state == "RECONCILIATION_REQUIRED"
