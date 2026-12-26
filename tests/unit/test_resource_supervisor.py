"""Resource supervisor (Phase 2C): admission headroom, floor breach, stop action. Memory readings are injected."""
import json, pathlib, sys, time
from types import SimpleNamespace

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / p) for p in ("benchmarks", "benchmarks/phase1", "benchmarks/phase3", "benchmarks/phase4", "benchmarks/phase5", "scripts", "sandbox/common")]
import artifacts as A  # noqa: E402
import resource_supervisor as R  # noqa: E402


def sup(readings, **kw):
    it = iter(readings); last = [readings[-1]]
    def read():
        last[0] = next(it, last[0]); return last[0]
    return R.Supervisor(floor_gb=2.0, headroom_gb=1.0, reader=read, sleep=lambda s: None, clock=_clock(), **kw)


def _clock():
    t = [0.0]
    def now(): t[0] += 1.0; return t[0]
    return now


def test_start_is_refused_without_headroom():
    with pytest.raises(R.ResourceBlocked): sup([2.5]).admit(start=True, max_wait_s=5)          # above the floor, below floor + headroom


def test_admission_pauses_until_memory_recovers():
    s = sup([2.1, 2.2, 3.4]); s.admit(max_wait_s=60)
    assert [e["event"] for e in s.events] == ["paused", "resumed"]


def test_floor_breach_runs_stop_action_once_and_blocks():
    stopped = []
    s = sup([1.5, 1.4, 1.3, 1.2], on_breach=lambda: stopped.append(1), breach_samples=2)
    for _ in range(4): s.sample()
    assert stopped == [1] and s.breached
    with pytest.raises(R.ResourceBlocked): s.admit()


def test_single_dip_does_not_stop_the_workload():
    stopped = []
    s = sup([1.5, 3.5, 1.5, 3.5], on_breach=lambda: stopped.append(1), breach_samples=2)
    for _ in range(4): s.sample()
    assert not stopped and not s.breached and s.min_free_gb == 1.5


def test_real_reader_returns_plausible_value():
    assert 0.0 < R.free_ram_gb() < 4096


def breached(on_breach=None):
    s = sup([1.0, 1.0], on_breach=on_breach, breach_samples=2)
    s.sample(); s.sample()
    return s


def test_a_poll_pause_aborts_once_the_active_supervisor_is_breached():
    R.pause(0)                                                   # no active supervisor: an ordinary pause
    with breached():
        with pytest.raises(R.ResourceBlocked): R.pause(0)
    R.pause(0)


def test_a_breach_marks_the_run_invalid(tmp_path):
    run = A.Run.create("phase6", "guard", root=tmp_path)
    s = sup([3.0, 1.0, 1.0], breach_samples=2)
    with pytest.raises(R.ResourceBlocked):
        with R.guarded(s, run):
            for _ in range(10): s.sample(); R.pause(0)
    run.finalize()
    verdict = json.loads((run.dir / "INVALID.json").read_text())
    assert verdict["valid"] is False and verdict["resources"]["breached"] and s.report()["valid"] is False


def test_a_breach_nothing_noticed_still_marks_the_run_invalid(tmp_path):
    run = A.Run.create("phase6", "guard", root=tmp_path)
    s = sup([1.0, 1.0], breach_samples=2)
    with pytest.raises(R.ResourceBlocked):
        with R.guarded(s, run): s.sample(); s.sample()
    assert (run.dir / "INVALID.json").exists()


class StuckClient:
    """Every execution stays unfinished, so only the supervisor can end a wait."""
    def __init__(self, *a, **k): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def get(self, *a, **k): return SimpleNamespace(json=lambda: {"state": "RUNNING"})


@pytest.mark.parametrize("harness", ["orders", "onboarding", "approvals", "supplier"])
def test_every_harness_wait_stops_on_a_breach(harness, monkeypatch):
    if harness == "orders":
        import run_orders
        call = lambda: run_orders.wait(StuckClient(), ["e1"], timeout=5)
    elif harness == "onboarding":
        import harness as phase1
        monkeypatch.setattr(phase1.httpx, "Client", StuckClient)
        monkeypatch.setitem(phase1.KEY, "ta", "unused")
        call = lambda: phase1.wait(["e1"], timeout=5)
    elif harness == "approvals":
        import run_oversight
        call = lambda: run_oversight.Bench.until(SimpleNamespace(state=lambda e: {"state": "RUNNING"}), ["e1"], {"SUCCEEDED"}, timeout=5)
    else:
        import run_supplier
        bench = SimpleNamespace(states=lambda ids: {e: "RUNNING" for e in ids}, codes={})
        call = lambda: run_supplier.Bench.drive(bench, [{"case_id": "c"}], {"c": ["e1"]}, timeout=5)
    started = time.monotonic()
    with breached():
        with pytest.raises(R.ResourceBlocked): call()
    assert time.monotonic() - started < 2
