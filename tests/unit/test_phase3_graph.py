"""Phase 3 workflow graph: validation of bindings / transforms / cycles, deterministic routing with recorded evidence."""
import copy

import pytest
from pydantic import ValidationError

from pilot.execution.runner import branch_decision
from pilot.workflows.fulfillment import definition_dict
from pilot.workflows.models import WorkflowDefinition
from pilot.workflows.validate import validate_definition

CONNS = {"oms", "warehouse"}


def codes(d):
    return {i.code for i in validate_definition(WorkflowDefinition.model_validate(d), CONNS)}


def step(d, sid):
    return next(s for s in d["steps"] if s["id"] == sid)


def test_fulfillment_definition_is_valid_and_hash_is_stable():
    assert codes(definition_dict()) == set()
    assert WorkflowDefinition.model_validate(definition_dict()).content_hash() == WorkflowDefinition.model_validate(definition_dict()).content_hash()


def test_cycle_is_rejected():
    d = definition_dict(); step(d, "fetch_order")["depends_on"] = ["decide"]
    assert "CYCLE" in codes(d)


def test_transform_binding_to_a_non_ancestor_or_unknown_input_is_rejected():
    d = definition_dict(); step(d, "compare")["transforms"]["quantities"]["ordered"] = {"ref": "steps.oms_readback.output.sync_status"}
    assert "INVALID_BINDING" in codes(d)
    d = definition_dict(); step(d, "compare")["transforms"]["quantities"]["ordered"] = {"ref": "input.nope"}
    assert "INVALID_BINDING" in codes(d)


@pytest.mark.parametrize("bad", [{"op": "python", "code": "1"}, {"op": "compare_quantities", "ordered": {"ref": "input.order_id"}}, {"op": "select", "source": {"ref": "os.environ"}, "fields": ["a"]}])
def test_unsupported_transform_is_rejected_by_the_contract(bad):
    d = definition_dict(); step(d, "compare")["transforms"]["quantities"] = bad
    with pytest.raises(ValidationError):
        WorkflowDefinition.model_validate(d)


def ctx(*, wh="found", outcome="full", sync="PENDING", ref=None, units=0, ship="SHP-100001", ack="Not acknowledged", done=2):
    shipment = {"status": wh} if wh != "found" else {"status": wh, "record": {"status": "Shipped", "shipment_ref": ship, "ack": ack}}
    steps = {"lookup_shipment": {"output": {"shipment": shipment}}, "fetch_state": {"output": {"sync_status": sync, "shipment_ref": ref, "fulfilled_units": units, "version": 1}}}
    steps["compare"] = {"output": {"quantities": {"outcome": outcome, "fulfilled_units": done}} if wh == "found" else {}}
    return {"input": {"order_id": "ORD-00001"}, "steps": steps}


DECIDE = next(s for s in WorkflowDefinition.model_validate(definition_dict()).steps if s.id == "decide")


@pytest.mark.parametrize("facts,label", [
    ({}, "full"),
    ({"outcome": "partial", "done": 1}, "partial"),
    ({"wh": "absent"}, "no_shipment"),
    ({"outcome": "none", "done": 0}, "no_shipment"),
    ({"wh": "ambiguous"}, "conflict"),
    ({"outcome": "conflict"}, "conflict"),
    ({"sync": "SYNCED", "ref": "SHP-100001", "units": 2, "ack": "Acknowledged"}, "already_synced"),
    ({"sync": "SYNCED", "ref": "SHP-100001", "units": 2}, "ack_only"),
    ({"sync": "PARTIAL", "ref": "SHP-100001", "units": 1, "outcome": "partial", "done": 1}, "already_synced"),
    ({"sync": "PARTIAL", "ref": "SHP-100001", "units": 1}, "full"),
    ({"sync": "SYNCED", "ref": "SHP-999999", "units": 2}, "conflict"),
    ({"sync": "SYNCED", "ref": "SHP-100001", "units": 2, "outcome": "partial", "done": 1}, "conflict"),
    ({"sync": "PARTIAL", "ref": "SHP-100001", "units": 2, "outcome": "partial", "done": 1}, "conflict"),
])
def test_routing_is_deterministic_and_records_the_evidence_it_used(facts, label):
    out = branch_decision(DECIDE, ctx(**facts))
    assert out["branch"] == label and out == branch_decision(DECIDE, copy.deepcopy(ctx(**facts)))
    assert out["evidence"]["steps.lookup_shipment.output.shipment.status"] == facts.get("wh", "found")
