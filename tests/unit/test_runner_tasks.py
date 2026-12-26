"""A finished execution must not leave the runner's helper tasks behind ("Task was destroyed but it is pending")."""
import asyncio
from types import SimpleNamespace

from pilot.execution.runner import Runner


async def _left_after_run() -> set:
    runner = Runner(None, None, None, {}, heartbeat_s=60, evidence_days=1)  # type: ignore[arg-type]

    async def finished(*_): return "SUCCEEDED"

    runner._run = finished  # type: ignore[method-assign]
    assert await runner._run_guarded(SimpleNamespace(cancel_requested=False), None) == "SUCCEEDED"  # type: ignore[arg-type]
    return {t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()}


def test_run_leaves_no_pending_task():
    assert asyncio.run(_left_after_run()) == set()
