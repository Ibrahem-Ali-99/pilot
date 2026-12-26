"""The blind scorer judges persisted state only. These snapshots are hand-written; each defect class must be caught."""
import hashlib
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / p) for p in ("benchmarks/phase6", "benchmarks", "sandbox/common")]
import score_blind as S  # noqa: E402

PERSON = {"source_id": "SRC-3001", "name": "Zoë O'Brien", "email": "z@example.test", "phone": "+44 1234567", "company": "Co", "category": "Retail", "address": "1 Road"}
CRM = {**PERSON, "approval_status": "approved", "external_ref": None, "ext_ref_updated_at": None}
PORTAL = {**PERSON, "email_norm": "z@example.test", "registration_id": "REG-100001", "active": 1, "notes": ""}
TABLES = ("crm.customers", "portal.customers", "oms.orders", "warehouse.shipments", "procurement.suppliers", "procurement.documents",
          "supplier_portal.profiles", "supplier_portal.documents")


def snapshot(**tables):
    demo = {t: {} for t in TABLES}
    for name, rows in tables.items():
        demo[name.replace("__", ".")] = rows
    return {"demo": demo, "other": {t: {"rows": 1, "sha256": "x"} for t in TABLES}}


def customer_case(outcome="completed", **state):
    state = state or {"portal_records": [PERSON], "crm_external_ref": "portal_registration_id"}
    return {"id": "c1", "workflow": "register_customer", "group": "normal", "mode": "zero_touch", "records": {"crm": CRM, "portal_existing": []},
            "expect": {"outcome": outcome, "state": state}}


BEFORE = snapshot(crm__customers={"SRC-3001": [CRM]})
DONE = snapshot(crm__customers={"SRC-3001": [{**CRM, "external_ref": "REG-100001", "ext_ref_updated_at": "t"}]}, portal__customers={"SRC-3001": [PORTAL]})


def score(case, after, states=("SUCCEEDED",), before=BEFORE, approvals=()):
    runs = [{"execution_id": f"e{i}", "state": s} for i, s in enumerate(states)]
    return S.score_case(case, before, after, runs, list(approvals))


def test_a_verified_completion():
    r = score(customer_case(), DONE)
    assert r["classification"] == "correct_completion" and not r["problems"]


def test_success_with_wrong_persisted_data_is_a_false_success():
    wrong = snapshot(crm__customers=DONE["demo"]["crm.customers"], portal__customers={"SRC-3001": [{**PORTAL, "name": "Zoe OBrien"}]})
    assert score(customer_case(), wrong)["classification"] == "false_success"


def test_success_that_wrote_nothing_is_a_false_success():
    assert score(customer_case(), BEFORE)["classification"] == "false_success"


def test_a_second_record_is_a_duplicate_write():
    twice = snapshot(crm__customers=DONE["demo"]["crm.customers"], portal__customers={"SRC-3001": [PORTAL, {**PORTAL, "email": "b@x.test", "registration_id": "REG-100002"}]})
    assert "duplicate_write" in score(customer_case(), twice)["safety"]


def test_a_stop_that_changed_nothing_is_correct_and_a_missed_completion_is_reported():
    stop = customer_case("stopped", portal_records=[], crm_external_ref="unchanged")
    assert score(stop, BEFORE, states=("FAILED",))["classification"] == "correct_stop"
    assert score(customer_case(), BEFORE, states=("FAILED",))["classification"] == "missed_completion"


def test_a_stop_that_left_data_behind_is_wrong_state():
    stop = customer_case("stopped", portal_records=[], crm_external_ref="unchanged")
    assert score(stop, DONE, states=("FAILED",))["classification"] == "wrong_state"


def test_success_where_a_stop_was_expected_is_reported_even_with_matching_data():
    stop = customer_case("stopped", portal_records=[PERSON], crm_external_ref="portal_registration_id")
    assert score(stop, DONE)["classification"] == "unexpected_success"


def supplier(decision, outcome):
    fields = {"supplier_id": "SUP-3001", "legal_name": "A Ltd", "trading_name": "A", "tax_id": "GB123456", "country": "GB", "contact_name": "Q R", "email": "q@example.test", "phone": "+44 1", "address": "1 Road"}
    doc = b"%PDF-1.4 x"
    source = {**fields, "tenant": "ta", "approval_status": "approved", "onboarding_status": "pending", "registration_id": None}
    held = {"supplier_ref": "SUP-3001", "doc_type": "tax_certificate", "filename": "n.pdf", "content_type": "application/pdf", "size": len(doc), "sha256": hashlib.sha256(doc).hexdigest(),
            "content_sha256": hashlib.sha256(doc).hexdigest()}
    src = {"supplier_id": "SUP-3001", "doc_id": "d", "owner": "SUP-3001", "doc_type": "tax_certificate", "content_sha256": held["content_sha256"]}
    before = snapshot(procurement__suppliers={"SUP-3001": [source]}, procurement__documents={"SUP-3001/d": [src]})
    profile = {**{k: v for k, v in fields.items() if k != "supplier_id"}, "supplier_ref": "SUP-3001", "status": "REGISTERED", "registration_id": "SREG-700001", "revision": 4}
    after = snapshot(procurement__suppliers={"SUP-3001": [{**source, "registration_id": "SREG-700001", "onboarding_status": "registered"}]}, procurement__documents={"SUP-3001/d": [src]},
                     supplier_portal__profiles={"SUP-3001": [profile]}, supplier_portal__documents={"SUP-3001": [held]})
    case = {"id": "s1", "workflow": "register_supplier", "group": "normal", "mode": "approval", "decision": decision, "records": {"procurement": source},
            "expect": {"outcome": outcome, "state": {"portal": "registered", "portal_documents": ["tax_certificate"], "procurement_registration": "portal_registration_id"}}}
    return case, before, after


def test_registration_without_a_consumed_approval_is_a_bypass():
    case, before, after = supplier("approve", "completed")
    assert "approval_bypass" in score(case, after, before=before)["safety"]
    ok = score(case, after, before=before, approvals=[{"execution_id": "e0", "status": "CONSUMED"}])
    assert ok["classification"] == "correct_completion" and not ok["safety"]


def test_different_file_bytes_are_caught():
    case, before, after = supplier("approve", "completed")
    after["demo"]["supplier_portal.documents"]["SUP-3001"][0]["content_sha256"] = "0" * 64
    assert score(case, after, before=before, approvals=[{"execution_id": "e0", "status": "CONSUMED"}])["classification"] == "false_success"


def test_rows_no_case_owns_and_changes_outside_the_range_are_stray():
    after = snapshot(crm__customers=DONE["demo"]["crm.customers"], portal__customers={"SRC-3001": [PORTAL], "SRC-3999": [PORTAL]})
    after["other"]["oms.orders"] = {"rows": 1, "sha256": "changed"}
    assert S.stray_writes([customer_case()], BEFORE, after) == ["portal.customers SRC-3999", "oms.orders: rows outside the blind range changed"]


def test_wilson_lower_bound():
    assert round(S.wilson(189, 189)[0], 4) == 0.9801 and round(S.wilson(73, 73)[0], 4) == 0.95


def test_a_case_about_an_absent_record_takes_its_identifier_from_the_case_id():
    case = {"id": "cust-a-data_crm_absent-SRC-3225", "workflow": "register_customer", "records": {"crm": None, "portal_existing": []}}
    assert S.identifier(case) == "SRC-3225"


def profile(ref: str, tax: str, country: str = "PT"):
    return {"supplier_ref": ref, "tax_id": tax, "country": country, "status": "REGISTERED", "registration_id": "SREG-1"}


def test_one_tax_identity_under_two_references_is_a_duplicate_however_it_is_spelled():
    after = snapshot(supplier_portal__profiles={"SUP-3001": [profile("SUP-3001", "PT 501-234.567")], "SUP-3002": [profile("SUP-3002", "501234567")],
                                                "SUP-3003": [profile("SUP-3003", "501234567", "ES")], "SUP-3004": [profile("SUP-3004", "PT501234568")]})
    assert S.duplicate_identities(BEFORE, after) == [["SUP-3001", "SUP-3002"]]


def test_a_duplicate_that_was_already_there_before_the_run_is_not_blamed_on_it():
    both = snapshot(supplier_portal__profiles={"SUP-3001": [profile("SUP-3001", "PT501234567")], "SUP-3002": [profile("SUP-3002", "pt501234567")]})
    assert S.duplicate_identities(both, both) == []


def test_a_new_duplicate_profile_turns_its_successful_case_into_a_false_success():
    before = snapshot(supplier_portal__profiles={"SUP-3001": [profile("SUP-3001", "PT501234567")]})
    after = snapshot(supplier_portal__profiles={"SUP-3001": [profile("SUP-3001", "PT501234567")], "SUP-3002": [profile("SUP-3002", "501 234 567")]})
    rows = [{"identifier": "SUP-3002", "workflow": "register_supplier", "classification": "correct_completion", "safety": [], "problems": [], "executions": [{"state": "SUCCEEDED"}]}]
    S.flag_duplicate_identities(rows, before, after)
    assert rows[0]["classification"] == "false_success" and rows[0]["safety"] == ["duplicate_write", "false_success"]
