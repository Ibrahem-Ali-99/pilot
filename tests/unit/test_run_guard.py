"""The safeguards of long benchmark runs: a stalled or overlong run must stop and be marked invalid, and a timeout is never a result."""
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "benchmarks"))
import run_guard as G  # noqa: E402


def test_stall_only_when_work_waits_and_nothing_is_claimed_or_finished():
    d = G.StallDetector(stall_s=300, total_s=10_000, start=0)
    assert d.observe(0, waiting=3, mark="a") is None
    assert d.observe(299, waiting=3, mark="a") is None
    assert "300 s" in d.observe(300, waiting=3, mark="a")


def test_progress_or_an_empty_queue_resets_the_stall_clock():
    d = G.StallDetector(stall_s=300, total_s=10_000, start=0)
    d.observe(0, waiting=1, mark="a")
    assert d.observe(250, waiting=1, mark="b") is None                   # something was claimed or finished
    assert d.observe(540, waiting=0, mark="b") is None                   # idle is not a stall
    assert d.observe(800, waiting=1, mark="b") is None
    assert d.observe(841, waiting=1, mark="b")


def test_an_unreadable_database_counts_as_no_progress():
    d = G.StallDetector(stall_s=300, total_s=10_000, start=0)
    d.observe(0, waiting=1, mark="a")
    assert d.observe(100, waiting=None, mark=None) is None
    assert d.observe(300, waiting=None, mark=None)


def test_total_limit_applies_even_with_progress():
    d = G.StallDetector(stall_s=300, total_s=600, start=0)
    assert d.observe(590, waiting=1, mark="x") is None
    assert "total limit" in d.observe(601, waiting=1, mark="y")


def test_three_timeouts_in_a_row_end_the_run_and_timeouts_are_counted_apart():
    t = G.Timeouts()
    for timed_out in (False, True, True, False, True, True):
        t.note(timed_out)
    assert (t.completed, t.timed_out) == (2, 4)
    with pytest.raises(G.RunInvalid, match="3 timeouts in a row"):
        t.note(True)


@pytest.mark.parametrize("child, poll, limits, valid, why", [
    ("import time; time.sleep(60)", (1, "same"), dict(stall_s=1, total_s=30), False, "nothing claimed or finished"),
    ("import time; time.sleep(60)", (0, "same"), dict(stall_s=30, total_s=1), False, "total limit"),
    ("print('ok')", (0, "same"), dict(stall_s=30, total_s=30), True, ""),
    ("raise SystemExit(2)", (0, "same"), dict(stall_s=30, total_s=30), False, "exit code 2"),
])
def test_guarded_command_is_stopped_and_judged(tmp_path, child, poll, limits, valid, why):
    result = G.supervise([sys.executable, "-c", child], lambda: poll, log=tmp_path / "log", interval=0.2, **limits)
    assert result["valid"] is valid and why in result["reason"] and result["seconds"] < 20


def test_smoke_selection_covers_every_pool_and_workflow():
    make = lambda i, wf, mode, kill, decision=None: {"id": str(i), "workflow": wf, "mode": mode, "kill_worker": kill, "decision": decision, "group": "normal"}
    cases = [make(i, wf, None, None) for i, wf in enumerate(["register_customer"] * 50 + ["sync_fulfillment"] * 20 + ["register_supplier"] * 20)]
    cases += [make(100 + i, "register_supplier", "approval", None, d) for i, d in enumerate(["approve"] * 20 + ["reject"] * 5 + ["none"] * 5)]
    cases += [make(200 + i, "register_customer", None, {"when": "before"}) for i in range(8)] + [make(300, "register_supplier", "approval", {"when": "after"}, "approve")]
    got = G.smoke_cases(cases)
    assert len(got) == 10 and len({c["id"] for c in got}) == 10
    assert {(c["mode"] == "approval", bool(c["kill_worker"])) for c in got} == {(False, False), (False, True), (True, False), (True, True)}
    assert {c["workflow"] for c in got} == {"register_customer", "sync_fulfillment", "register_supplier"}
    assert {c["decision"] for c in got} >= {"approve", "reject"}


def test_a_program_path_relative_to_the_project_can_be_started(tmp_path):
    exe = pathlib.Path(sys.executable)
    root = pathlib.Path(__file__).resolve().parents[2]
    if not exe.is_relative_to(root): pytest.skip("interpreter is outside the project")
    result = G.supervise([exe.relative_to(root).as_posix(), "-c", "print(1)"], lambda: (0, 0), log=tmp_path / "log", interval=0.2, stall_s=30, total_s=30)
    assert result["valid"]


def test_idempotency_keys_stay_within_the_api_limit_and_stay_distinct():
    run = "20261223T214100Z-blind-round1-postfix-cases-already-seen-smoke-a26918"
    keys = {G.submission_key(run, case, i) for case in ("x" * 90 + "-1", "x" * 90 + "-2") for i in range(3)}
    assert len(keys) == 6 and all(len(k) <= 128 for k in keys)
