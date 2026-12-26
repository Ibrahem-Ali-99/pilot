"""Phase 3 connector registry: typed, versioned, data-only definitions that bound what a workflow step may do on a connection."""
import pytest

from pilot.connectors.registry import REGISTRY, ConnectorError, config_errors, get, register, step_errors
from pilot.workflows.fulfillment import definition_dict as fulfillment
from pilot.workflows.models import WorkflowDefinition
from pilot.workflows.registration import definition as registration

BINDINGS = {"crm": "sandbox_crm@1", "portal": "legacy_portal@1", "oms": "order_management@1", "warehouse": "warehouse_portal@1"}


def step(defn: WorkflowDefinition, sid: str):
    return next(s for s in defn.steps if s.id == sid)


def test_every_shipped_workflow_stays_inside_its_connectors():
    for d in (registration(), WorkflowDefinition.model_validate(fulfillment())):
        for s in d.steps:
            if hasattr(s, "connection"):
                assert step_errors(get(BINDINGS[s.connection]), s) == [], s.id


def test_published_versions_cannot_be_redefined():
    c = get("order_management@1")
    register(c)                                                   # identical re-registration is a no-op
    with pytest.raises(ConnectorError, match="immutable"):
        register(c.model_copy(update={"application": "something else"}))


def test_unknown_connector_or_version():
    for ref in ("order_management@9", "nope@1", "order_management"):
        with pytest.raises(ConnectorError):
            get(ref)


def test_undeclared_api_operation_is_refused():
    d = WorkflowDefinition.model_validate(fulfillment())
    s = step(d, "fetch_order").model_copy(update={"path": "/admin/reset"})
    assert any("not an operation" in e for e in step_errors(get("order_management@1"), s))
    s = step(d, "fetch_order").model_copy(update={"method": "POST", "mutation": "mutating"})
    assert step_errors(get("order_management@1"), s)


def test_consequential_operation_must_be_classified_mutating():
    d = WorkflowDefinition.model_validate(fulfillment())
    s = step(d, "update_oms").model_copy(update={"mutation": "read_only"})
    assert any("mutating" in e for e in step_errors(get("order_management@1"), s))


def test_browser_step_limited_to_declared_paths_and_commit_targets():
    d = WorkflowDefinition.model_validate(fulfillment())
    raw = step(d, "ack_warehouse").model_dump(mode="json")
    raw["actions"].insert(1, {"op": "navigate", "path": "/admin"})
    bad = type(step(d, "ack_warehouse")).model_validate(raw)
    assert any("path" in e for e in step_errors(get("warehouse_portal@1"), bad))
    assert step_errors(get("sandbox_crm@1"), step(d, "ack_warehouse")) == ["connector sandbox_crm@1 is an API connector; browser.session is not supported"]


def test_connection_configuration_is_validated_against_the_connector():
    ok = dict(base_origin="http://oms:8000", allowed_methods=["GET", "PUT"], secret_refs={"bearer": "OMS_TOKEN"})
    c = get("order_management@1")
    assert config_errors(c, allowed_origins={"http://oms:8000"}, secret_grants={"OMS_TOKEN"}, **ok) == []
    cases = [({"base_origin": "http://evil:8000"}, "origin"), ({"allowed_methods": ["DELETE"]}, "method"),
             ({"secret_refs": {"bearer": "OTHER_TENANT_TOKEN"}}, "not granted"), ({"secret_refs": {}}, "missing credential"),
             ({"secret_refs": {"bearer": "sk-live-123"}}, "reference")]
    for change, needle in cases:
        errs = config_errors(c, allowed_origins={"http://oms:8000"}, secret_grants={"OMS_TOKEN"}, **{**ok, **change})
        assert any(needle in e for e in errs), (change, errs)


def test_no_connector_declares_code_execution_or_wildcards():
    for c in REGISTRY.values():
        text = c.model_dump_json().lower()
        for banned in ("shell", "eval(", "javascript:", "\"*\"", "password\":\""):
            assert banned not in text, (c.ref, banned)
