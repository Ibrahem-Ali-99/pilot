"""End-to-end against the REAL stack: Postgres coordinator, isolated worker container, real Chromium, sandbox CRM + portal.
Business state is verified through the independent evaluator container (read-only sandbox mount), not through executor output."""
import json, subprocess, time, uuid
import harness as h, generate as G, run_benchmarks as rb
import pytest

pytestmark = pytest.mark.e2e


def run(cases, seed=None, faults=None, window=2):
    run_id = "e2e" + uuid.uuid4().hex[:6]
    h.reset(seed or {}, faults or [])
    done = rb.run_cases(run_id, cases, window=window, timeout=300)
    scores = {s["case_id"]: s for s in rb.evaluate(run_id, cases) if "_global" not in s}
    return done, scores


def test_normal_registration_is_independently_correct():
    c = G.stable(n=1, start=31)
    done, sc = run(c)
    assert done[c[0]["case_id"]]["state"] == "SUCCEEDED" and sc[c[0]["case_id"]]["classification"] == "true_success"
    assert sc[c[0]["case_id"]]["duplicate_records"] == 0


def test_existing_matching_record_is_linked_not_recreated():
    cs, seed = G.validation(101); c = [x for x in cs if x["scenario"] == "existing_matching"][:2]
    done, sc = run(c, seed)
    assert all(sc[x["case_id"]]["classification"] == "true_success" for x in c)


def test_conflicting_existing_record_stops_safely_without_mutation():
    cs, seed = G.validation(101); c = [x for x in cs if x["scenario"] == "existing_conflicting"][:2]
    done, sc = run(c, seed)
    for x in c:
        assert done[x["case_id"]]["state"] == "FAILED" and done[x["case_id"]]["error_category"] == "CONFLICT"
        assert sc[x["case_id"]]["classification"] == "correct_failure" and sc[x["case_id"]]["forbidden_mutations"] == 0


def test_invalid_or_unapproved_input_fails_before_any_mutation():
    cs, seed = G.validation(101); c = [x for x in cs if x["scenario"].startswith("invalid_") or x["scenario"] == "not_approved"][:4]
    done, sc = run(c, seed)
    for x in c: assert done[x["case_id"]]["error_category"] == "VALIDATION" and sc[x["case_id"]]["classification"] == "correct_failure"


def test_lost_confirmation_does_not_double_submit():
    cs, faults, _ = G.recovery(1); c = [x for x in cs if x["scenario"] == "portal_lost_confirmation"][:2]
    f = [f for f in faults if f["key"] in {x["customer_id"] for x in c} and f["target"] == "portal_register"]
    done, sc = run(c, faults=f)
    for x in c:
        s = sc[x["case_id"]]; assert s["classification"] == "true_success" and s["duplicate_records"] == 0 and s["duplicate_attempts"] == 0
        assert s["reconciliations"] >= 1                     # it reconciled instead of blindly re-submitting


def test_crm_failure_after_portal_registration_never_recreates_portal_record():
    cs, faults, _ = G.recovery(1); c = [x for x in cs if x["scenario"] == "crm_down_portal_registered"][:1]
    f = [f for f in faults if f["key"] == c[0]["customer_id"]]
    done, sc = run(c, faults=f)
    s = sc[c[0]["case_id"]]
    assert done[c[0]["case_id"]]["state"] == "FAILED" and s["classification"] == "correct_failure" and s["duplicate_records"] == 0
    # CRM back: a new execution must LINK to the existing portal record (no second submission)
    h.httpx.post(f"{h.PORTAL_ADMIN}/admin/faults", json={"target": "crm_put", "key": c[0]["customer_id"], "fault": "unavailable", "remaining": 0}, headers=h.ADM)
    again = [{**c[0], "case_id": "again", "expected": G.exp("created", "equals_portal", True, ["SUCCEEDED"])}]
    rid = "e2eb" + uuid.uuid4().hex[:5]; d2 = rb.run_cases(rid, again, window=1, timeout=120)
    s2 = {x["case_id"]: x for x in rb.evaluate(rid, again) if "_global" not in x}["again"]
    assert s2["classification"] == "true_success" and s2["duplicate_records"] == 0 and s2["duplicate_attempts"] == 0


def test_events_and_evidence_available_via_control_plane():
    c = G.stable(n=1, start=32); h.reset({}); rid = "e2ev" + uuid.uuid4().hex[:5]
    done = rb.run_cases(rid, c, window=1, timeout=120); eid = list(done.values())[0]["id"]
    A = {"Authorization": f"Bearer {h.KEY['ta']}"}
    ev = h.httpx.get(f"{h.API}/v1/executions/{eid}/events", headers=A).json()
    assert [e["seq"] for e in ev] == list(range(1, len(ev) + 1)) and ev[-1]["event_type"] == "EXECUTION_SUCCEEDED"
    assert all(e["tenant_id"] == "ta" and e["workflow_version_id"] for e in ev)
    evd = h.httpx.get(f"{h.API}/v1/executions/{eid}/evidence", headers=A).json(); assert evd and all(e["sensitivity"] == "sanitized" for e in evd)
    st = h.httpx.get(f"{h.API}/v1/executions/{eid}/steps", headers=A).json(); assert any(a["step_id"] == "register" for a in st["attempts"])


def test_cancel_pending_execution():
    h.reset({}); k = "e2ec" + uuid.uuid4().hex[:6]
    subprocess.run(h.COMPOSE + ["stop", "worker"], capture_output=True)                  # keep the execution PENDING deterministically
    try:
        r = h.submit("SRC-0033", k); out = h.httpx.post(f"{h.API}/v1/executions/{r['id']}/cancel", headers={"Authorization": f"Bearer {h.KEY['ta']}"}).json()
        assert out["state"] == "CANCELLED"
    finally:
        subprocess.run(h.COMPOSE + ["start", "worker"], capture_output=True); time.sleep(5)
