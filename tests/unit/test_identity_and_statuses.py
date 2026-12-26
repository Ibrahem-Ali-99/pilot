"""One supplier identity has one reading however it is spelled, a status nobody listed never counts as permission to write,
and the approver is told when what they see is shortened."""
import pytest

from pilot.approvals.service import reviewable
from pilot.core.errors import PilotError
from pilot.evidence.sanitize import carry
from pilot.execution.runner import branch_decision
from pilot.integrations.browser import profile_state
from pilot.workflows import fulfillment, registration, supplier
from pilot.workflows.conditions import evaluate
from pilot.workflows.rules import TAX_ID, identity_key
from tests.unit.test_input_rules import customer_ok, supplier_ok


@pytest.mark.parametrize("tax_id", ["GBGD001", "CHE-123.456.789 MWST", "XAXX010101000", "ÑAB800101XY1", "P&G800101XY1", "123456", "76.123.456-K", "123 456 789"])
def test_identifiers_beyond_the_blind_cases_are_accepted(tax_id):
    assert supplier_ok(tax_id=tax_id)


@pytest.mark.parametrize("tax_id", ["PENDING1", "N/A", "000000000", "00-000-00", "DE  123456789", "DE--123456789", "-123456789", "123456789.", "123456789 ",
                                    "DE123456789;DROP", "DЕ123456789", "１２３４５６７８９", "123", "1" * 21])
def test_placeholders_malformed_and_lookalike_identifiers_are_refused(tax_id):
    assert not supplier_ok(tax_id=tax_id)


def test_the_tax_rule_fits_the_condition_length_limit():
    assert len(TAX_ID) <= 200


@pytest.mark.parametrize("spelling", ["PT501234567", "pt501234567", "PT 501 234 567", "PT.501.234.567", "PT-501-234-567", "501234567", "501/234/567"])
def test_every_spelling_of_one_identifier_has_one_identity(spelling):
    assert identity_key(spelling, "PT") == identity_key("PT501234567", "PT")


def test_different_identifiers_and_countries_stay_different():
    assert identity_key("PT501234567", "PT") != identity_key("PT501234568", "PT")
    assert identity_key("501234567", "PT") != identity_key("501234567", "ES")
    assert identity_key("EL123456789", "GR") == identity_key("123456789", "GR")
    assert identity_key("CHE-123.456.789", "CH") == identity_key("123456789", "CH")


@pytest.mark.parametrize("field", ["legal_name", "trading_name", "contact_name", "phone", "address"])
def test_surrounding_space_is_refused_because_the_target_screen_cannot_show_it(field):
    assert not supplier_ok(**{field: " Acme Trading"}) and not supplier_ok(**{field: "Acme Trading "})
    assert not customer_ok(name=" Ann Lee") and not customer_ok(company="Acme ")


def test_an_email_with_a_direction_override_is_refused_and_an_international_domain_is_not():
    assert not supplier_ok(email="a‮b@example.test") and not customer_ok(email="a\x07@example.test")
    assert supplier_ok(email="a@example.xn--p1ai") and customer_ok(email="jörg@bücher.example")


def order_branch(*, sync="PENDING", ack="Not acknowledged", wh="found", shipment="Shipped") -> str:
    step = next(s for s in fulfillment.definition().steps if s.id == "decide")
    record = {"status": shipment, "shipment_ref": "SHP-000001", "ack": ack}
    ctx = {"input": {"order_id": "ORD-00001"}, "steps": {
        "lookup_shipment": {"output": {"shipment": {"status": wh, **({"record": record} if wh == "found" else {})}}},
        "fetch_state": {"output": {"sync_status": sync, "shipment_ref": None, "fulfilled_units": 0, "version": 1}},
        "compare": {"output": {"quantities": {"outcome": "full", "fulfilled_units": 2}} if wh == "found" else {}}}}
    return branch_decision(step, ctx)["branch"]


@pytest.mark.parametrize("facts", [{"sync": "CANCELLED"}, {"sync": "ON_HOLD"}, {"sync": None}, {"ack": "Disputed"}, {"ack": ""}, {"wh": "ambiguous"}, {"wh": "unheard-of"},
                                   {"shipment": "Delivered"}, {"shipment": "shipped "}])
def test_an_unlisted_order_or_shipment_status_stops(facts):
    assert order_branch() == "full"
    assert order_branch(**facts) == "conflict"


def customer_branch(status: str, active: bool) -> str:
    step = next(s for s in registration.definition().steps if s.id == "decide")
    return branch_decision(step, {"input": {}, "steps": {"lookup_existing": {"output": {"existing": {"status": status, "active": active}}}}})["branch"]


def test_an_inactive_portal_record_is_not_linked():
    assert customer_branch("match", True) == "link"
    assert customer_branch("match", False) == "conflict"


def test_a_portal_status_nobody_listed_is_not_a_draft():
    assert profile_state("REGISTERED") == "registered" and profile_state("DRAFT") == "draft"
    assert profile_state("SUSPENDED") == profile_state("") == "unrecognized"


def test_a_supplier_record_in_an_unrecognized_state_stops():
    step = next(s for s in supplier.definition().steps if s.id == "decide")
    portal = {"status": "match", "profile": "unrecognized", "contact": "complete", "documents": "complete"}
    assert branch_decision(step, {"input": {}, "steps": {"lookup_portal": {"output": {"portal": portal}}}})["branch"] == "conflict"


def test_the_approver_is_told_when_the_display_is_shortened():
    assert reviewable({"fields": {"Address": "x" * 4000}}) == {"fields": {"Address": "x" * 4000}}
    shown = reviewable({"fields": {"Address": "x" * 4001}})
    assert shown["display_shortened"] is True and len(shown["fields"]["Address"]) == 4000


def test_the_refusal_names_the_field_and_never_the_value():
    with pytest.raises(PilotError) as e:
        carry({"supplier": {"address": "secret-looking " * 400}})
    assert "supplier.address" in e.value.message and "secret-looking" not in e.value.message


def test_the_supplier_workflow_claims_the_tax_identity_before_it_writes():
    steps = {s.id: s for s in supplier.definition().steps}
    assert steps["claim_tax_identity"].action == "control.claim_identity" and "claim_tax_identity" in steps["create_profile"].depends_on
    assert evaluate(steps["claim_tax_identity"].when, {"steps": {"decide": {"output": {"branch": "registered"}}}})


def test_ordinary_words_are_not_mistaken_for_credentials():
    data = {"company": "Torch Bearer Foundation", "note": "Bearer Securities Ltd", "residence": "Lisbon", "author": "Ana"}
    assert carry(data) == data and reviewable(data) == data
    for secret in ({"access_token": "x"}, {"sid": "x"}, {"note": "Bearer eyJhbGciOi.payload.sig"}, {"note": "bearer 9f8e7d6c5b4a"}):
        with pytest.raises(PilotError):
            carry(secret)


@pytest.mark.parametrize("ack, runs", [("Not acknowledged", True), ("Acknowledged", False)])
def test_an_already_acknowledged_shipment_is_recorded_without_acknowledging_again(ack, runs):
    """Blind round 2: a full shipment someone had already acknowledged, with the order system still pending, failed on the missing button."""
    steps = {s.id: s for s in fulfillment.definition().steps}
    ctx = {"input": {}, "steps": {"decide": {"output": {"branch": "full"}}, "lookup_shipment": {"output": {"shipment": {"status": "found", "record": {"ack": ack}}}}}}
    assert evaluate(steps["update_oms"].when, ctx)
    assert evaluate(steps["preflight_ack"].when, ctx) is runs and evaluate(steps["ack_warehouse"].when, ctx) is runs
    assert evaluate(steps["verify_ack"].when, ctx)                          # the acknowledgement is still verified independently
