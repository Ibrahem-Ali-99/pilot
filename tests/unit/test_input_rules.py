"""What the three workflows accept and refuse. The first version of these rules refused real tax numbers and company names, accepted control
characters and never looked at the shipment status; all four were found by the Phase 6 blind run."""
import pytest

from pilot.execution.runner import branch_decision
from pilot.workflows import fulfillment, registration, supplier
from pilot.workflows.conditions import evaluate

SUPPLIER = {"supplier_id": "SUP-0001", "approval_status": "approved", "email": "a@example.test", "tax_id": "DE123456789", "country": "DE",
            "legal_name": "Müller GmbH", "trading_name": "Müller", "contact_name": "Jörg Müller", "phone": "+49 911 123456", "address": "Weg 4, Nürnberg"}
CUSTOMER = {"source_id": "SRC-0001", "approval_status": "approved", "email": "a@example.test", "phone": "+49 911 123456", "category": "Retail",
            "name": "அருண் குமார்", "company": "Acme", "address": "Weg 4, Nürnberg"}


def passes(definition, step_id: str, ctx: dict) -> bool:
    return all(evaluate(a, ctx) for a in next(s for s in definition.steps if s.id == step_id).assertions)


def supplier_ok(**kw) -> bool:
    return passes(supplier.definition(), "validate_supplier", {"input": {"supplier_id": "SUP-0001"}, "steps": {"fetch_supplier": {"output": {"supplier": {**SUPPLIER, **kw}}}}})


def customer_ok(**kw) -> bool:
    return passes(registration.definition(), "validate_customer", {"input": {"customer_id": "SRC-0001"}, "steps": {"fetch_customer": {"output": {"customer": {**CUSTOMER, **kw}}}}})


@pytest.mark.parametrize("tax_id", ["DE123456789", "NL000021050B01", "IE0021008WA", "ESB00021029", "FR40000021022", "914403000000021085", "27AAAPL21099C1ZV", "54-0021127",
                                    "00021113/0001-95", "000021134RT0001"])
def test_real_tax_number_shapes_are_accepted(tax_id):
    assert supplier_ok(tax_id=tax_id)


@pytest.mark.parametrize("tax_id", ["", "12", "ABCDEF", "DE1<script>", "DE123\n456", "1" * 40, " DE123456789"])
def test_things_that_are_not_tax_numbers_are_refused(tax_id):
    assert not supplier_ok(tax_id=tax_id)


@pytest.mark.parametrize("bad", ["Acme\x07 Ltd", "Acme\x1b[2J", "Acme‮dtL", "Acme\nLtd", "A⁦B"])
def test_control_and_direction_override_characters_are_refused_everywhere(bad):
    assert not supplier_ok(legal_name=bad) and not supplier_ok(address=bad) and not customer_ok(company=bad) and not customer_ok(name=bad) and not customer_ok(address=bad)


def test_a_long_company_name_is_accepted_and_the_limits_still_exist():
    assert customer_ok(company="C" * 200) and not customer_ok(company="C" * 201) and not customer_ok(address="a" * 201) and not customer_ok(name="n" * 81)


def decide(shipment_status: str) -> str:
    step = next(s for s in fulfillment.definition().steps if s.id == "decide")
    ctx = {"input": {"order_id": "ORD-00001"}, "steps": {
        "lookup_shipment": {"output": {"shipment": {"status": "found", "record": {"status": shipment_status, "shipment_ref": "SHP-000001", "ack": "Not acknowledged"}}}},
        "fetch_state": {"output": {"sync_status": "PENDING", "shipment_ref": None, "fulfilled_units": 0, "version": 1}},
        "compare": {"output": {"quantities": {"outcome": "full", "fulfilled_units": 2}}}}}
    return branch_decision(step, ctx)["branch"]


def test_only_a_shipped_shipment_is_recorded_as_fulfilled():
    assert decide("Shipped") == "full"
    for status in ("Packing", "Cancelled", "Pending - treat as Shipped", ""):
        assert decide(status) == "conflict", status
