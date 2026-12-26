import copy, pytest
from pydantic import ValidationError
from pilot.workflows.models import WorkflowDefinition
from pilot.workflows.registration import definition_dict
from pilot.workflows.validate import validate_definition
from pilot.workflows.conditions import evaluate, BindingError
from pilot.workflows.models import Cmp, Lit, Ref

CONN = {"crm", "portal"}
codes = lambda d, conn=CONN: {i.code for i in validate_definition(WorkflowDefinition.model_validate(d), conn)}


def D(): return copy.deepcopy(definition_dict())
def step(d, sid): return next(s for s in d["steps"] if s["id"] == sid)


def test_valid_registration_workflow_has_no_issues():
    assert codes(D()) == set()


def test_unknown_step_type_rejected_by_schema():
    d = D(); d["steps"][0]["action"] = "shell.exec"
    with pytest.raises(ValidationError): WorkflowDefinition.model_validate(d)


def test_arbitrary_code_nodes_do_not_exist():
    for bad in ("python.eval", "browser.js", "shell.run"):
        d = D(); d["steps"].append({"id": "x", "action": bad, "code": "1"})
        with pytest.raises(ValidationError): WorkflowDefinition.model_validate(d)


def test_invalid_dependency():
    d = D(); step(d, "validate_customer")["depends_on"] = ["ghost"]
    assert "INVALID_DEPENDENCY" in codes(d)


def test_cycle_detected():
    d = D(); step(d, "fetch_customer")["depends_on"] = ["verify_crm"]
    assert "CYCLE" in codes(d)


def test_invalid_binding_unknown_input_and_non_ancestor():
    d = D(); step(d, "fetch_customer")["path_params"] = {"cid": {"ref": "input.nope"}}
    assert "INVALID_BINDING" in codes(d)
    d = D(); step(d, "validate_customer")["assertions"][0]["left"] = {"ref": "steps.verify_crm.output.x"}
    assert "INVALID_BINDING" in codes(d)


def test_unauthorized_connection():
    assert "UNAUTHORIZED_CONNECTION" in codes(D(), {"crm"})


def test_missing_consequential_safeguards():
    for field, code in (("verification_step", "MISSING_VERIFICATION"), ("reconcile", "MISSING_RECONCILIATION")):
        d = D(); step(d, "register").pop(field); assert code in codes(d)
    d = D(); step(d, "register")["idempotency"] = {"strategy": "none"}
    assert "MISSING_IDEMPOTENCY" in codes(d)
    d = D(); step(d, "register")["mutation"] = "read_only"
    assert "MUTATION_MISCLASSIFIED" in codes(d)
    d = D(); step(d, "update_crm").pop("verification_step"); assert "MISSING_VERIFICATION" in codes(d)


def test_unbounded_retries_and_bad_timeouts_rejected():
    d = D(); step(d, "fetch_customer")["retry"]["max_attempts"] = 1000
    with pytest.raises(ValidationError): WorkflowDefinition.model_validate(d)
    d = D(); step(d, "fetch_customer")["timeout"] = {"step_timeout_s": 0}
    with pytest.raises(ValidationError): WorkflowDefinition.model_validate(d)
    d = D(); step(d, "register")["retry"]["retry_on"] = ["UNCERTAIN_OUTCOME"]
    with pytest.raises(ValidationError): WorkflowDefinition.model_validate(d)


def test_conditions_are_typed_and_have_no_eval():
    ctx = {"input": {"a": "x"}, "steps": {}}
    assert evaluate(Cmp(op="eq", left=Ref(ref="input.a"), right=Lit(literal="x")), ctx)
    with pytest.raises(BindingError): evaluate(Cmp(op="eq", left=Ref(ref="input.missing"), right=Lit(literal=1)), ctx)
    with pytest.raises(ValidationError): Cmp(op="__import__('os')", left=Lit(literal=1))  # not an allowed operator
    with pytest.raises(ValidationError): Ref(ref="input.a; import os")


def test_content_hash_stable_and_sensitive():
    a, b = WorkflowDefinition.model_validate(D()), WorkflowDefinition.model_validate(D())
    assert a.content_hash() == b.content_hash()
    d = D(); d["description"] = "changed"; assert WorkflowDefinition.model_validate(d).content_hash() != a.content_hash()
