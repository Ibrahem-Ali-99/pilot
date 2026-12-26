"""Phase 3 triggers against real PostgreSQL: dedup, overlap, disabled, missed schedules, restart, concurrent schedulers, tenant scope."""
import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from pilot.execution.coordinator import Coordinator
from pilot.triggers import service as T


@pytest.fixture
def co(api_engine):
    return Coordinator(api_engine)


def cid(): return f"SRC-{uuid.uuid4().int % 10000:04d}"


async def make(api_engine, kind, *, tenant="ta", **config):
    return await T.create(api_engine, tenant, f"t-{uuid.uuid4().hex[:8]}", kind=kind, workflow_id="register_customer", workflow_version=None, config=config, actor="t")


async def count(api_engine, trigger_id):
    async with api_engine.connect() as c:
        return (await c.execute(text("SELECT count(*) FROM executions WHERE trigger_id=:i"), dict(i=trigger_id))).scalar_one()


async def due(owner_engine, trigger_id, ago_s):
    async with owner_engine.begin() as c:
        await c.execute(text("UPDATE triggers SET next_run_at = now() - make_interval(secs => :s) WHERE id=:i"), dict(s=ago_s, i=trigger_id))


async def test_duplicate_webhook_event_creates_one_execution(api_engine, co, seeded):
    t = await make(api_engine, "webhook", secret_ref="WEBHOOK_TEST", overlap="queue")
    payload = {"customer_id": cid()}
    results = await asyncio.gather(*(T.fire(api_engine, co, "ta", t["id"], event_id="evt-1", payload=payload, source="webhook") for _ in range(5)))
    assert len({r["execution_id"] for r in results}) == 1 and sum(not r["duplicate"] for r in results) == 1
    assert await count(api_engine, t["id"]) == 1
    with pytest.raises(T.EventConflict):
        await T.fire(api_engine, co, "ta", t["id"], event_id="evt-1", payload={"customer_id": "SRC-0001" if payload["customer_id"] != "SRC-0001" else "SRC-0002"}, source="webhook")


async def test_overlap_skip_refuses_a_second_active_run(api_engine, co, seeded):
    t = await make(api_engine, "manual", input={"customer_id": cid()}, overlap="skip")
    a = await T.fire(api_engine, co, "ta", t["id"], event_id="m-1", payload=None, source="manual")
    b = await T.fire(api_engine, co, "ta", t["id"], event_id="m-2", payload=None, source="manual")
    assert a["status"] == "accepted" and b["status"] == "skipped_overlap" and b["execution_id"] is None


async def test_disabled_invalid_and_foreign_triggers_do_not_run(api_engine, co, seeded):
    t = await make(api_engine, "manual", input={"customer_id": cid()})
    with pytest.raises(T.TriggerError, match="not found"):
        await T.fire(api_engine, co, "tb", t["id"], event_id="x", payload=None, source="manual")
    await T.set_enabled(api_engine, "ta", t["id"], False)
    with pytest.raises(T.TriggerError, match="disabled"):
        await T.fire(api_engine, co, "ta", t["id"], event_id="x", payload=None, source="manual")
    bad = await make(api_engine, "webhook", secret_ref="WEBHOOK_TEST")
    r = await T.fire(api_engine, co, "ta", bad["id"], event_id="x", payload={"customer_id": "nope"}, source="webhook")
    assert r["status"] == "rejected" and await count(api_engine, bad["id"]) == 0
    with pytest.raises(T.TriggerError):
        await make(api_engine, "webhook", secret_ref="CRM_TOKEN")              # a connector credential can never sign webhooks


async def test_due_schedule_fires_once_even_with_two_schedulers(api_engine, owner_engine, co, seeded):
    t = await make(api_engine, "schedule", interval_s=3600, input={"customer_id": cid()})
    await due(owner_engine, t["id"], 5)
    await asyncio.gather(T.tick(api_engine, co), T.tick(api_engine, co), T.tick(api_engine, co))
    await T.tick(api_engine, co)
    assert await count(api_engine, t["id"]) == 1
    assert (await T.get(api_engine, "ta", t["id"]))["next_run_at"] > datetime.now(UTC)


@pytest.mark.parametrize("missed,runs", [("skip", 0), ("run_once", 1)])
async def test_missed_schedules_never_build_a_backlog(api_engine, owner_engine, co, seeded, missed, runs):
    t = await make(api_engine, "schedule", interval_s=60, input={"customer_id": cid()}, missed=missed, overlap="queue")
    await due(owner_engine, t["id"], 10 * 3600)                               # 600 missed intervals
    for _ in range(3): await T.tick(api_engine, co)
    assert await count(api_engine, t["id"]) == runs
    nxt = (await T.get(api_engine, "ta", t["id"]))["next_run_at"]
    assert timedelta(0) < nxt - datetime.now(UTC) <= timedelta(seconds=60)
