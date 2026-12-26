"""The supplier workflow's static guarantees: approvals cover the data, connectors allow exactly what it does, old versions keep their hash."""
import json

from pilot.approvals.service import data_refs, describe
from pilot.connectors.registry import get, step_errors
from pilot.workflows import fulfillment, registration
from pilot.workflows.supplier import definition
from pilot.workflows.validate import validate_definition

STEPS = {s.id: s for s in definition().steps}


def test_definition_is_valid_and_inside_its_connectors():
    assert validate_definition(definition(), ["procurement", "supplier_portal"]) == []
    for s in definition().steps:
        if name := getattr(s, "connection", None):
            assert step_errors(get("procurement@1" if name == "procurement" else "supplier_portal@1"), s) == [], s.id
    assert validate_definition(definition(), ["supplier_portal"]) != []          # the upload source must be an allowed connection too


def test_approval_covers_what_the_step_declares_even_with_an_empty_policy_bind():
    step = STEPS["finalize"]
    assert set(step.approval_bind) <= set(data_refs(step, []))
    ctx = {"input": {"supplier_id": "SUP-0001"}, "steps": {"fetch_supplier": {"output": {"supplier": {"phone": "1", "tax_id": "AE100000001"}}},
           "check_documents": {"output": {"files": [{"doc_type": "tax_certificate", "sha256": "a"}]}}, "confirm_documents": {"output": {"portal": {"held": []}}}}}
    before = describe(step, ctx, [])[1]
    for path, value in ((("fetch_supplier", "supplier", "phone"), "2"), (("check_documents", "files"), [{"doc_type": "tax_certificate", "sha256": "b"}])):
        changed = json.loads(json.dumps(ctx)); node = changed["steps"][path[0]]["output"]
        for key in path[1:-1]: node = node[key]
        node[path[-1]] = value
        assert describe(step, changed, [])[1] != before, path


def test_existing_published_definitions_keep_their_content_hash():
    for d in (registration.definition(), fulfillment.definition()):
        assert "approval_bind" not in d.canonical_json()
