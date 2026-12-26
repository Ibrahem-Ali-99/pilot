"""A human-confirmed mapping can be wrong. Before a consequential submission that used one, the connector must be able to verify the result independently."""
import pytest

from pilot.connectors.registry import ConnectorError, mapped_commit_preview
from pilot.workflows.conditions import evaluate
from pilot.workflows.registration import definition

TRACES = [{"target": "Company name", "chosen": "Account nickname", "outcome": "RESOLVED", "mapping": {"id": "m1", "version": 2, "failure": ""}},
          {"target": "Full name", "chosen": "Full name", "outcome": "RESOLVED", "mapping": None}]


def test_preview_lists_mapped_fields_with_the_mapping_version():
    assert mapped_commit_preview("legacy_portal@1", TRACES) == [{"field": "Company name", "control": "Account nickname", "mapping_id": "m1", "mapping_version": 2}]


@pytest.mark.parametrize("connector", ["warehouse_portal@1", "unassigned", "order_management@1"])
def test_mapped_submission_is_blocked_without_independent_field_verification(connector):
    with pytest.raises(ConnectorError, match="cannot be verified"):
        mapped_commit_preview(connector, TRACES)
    assert mapped_commit_preview(connector, TRACES[1:]) == []


def test_a_plausible_but_wrong_mapping_is_never_reported_as_success():
    """The portal read-back compares every business field; a value typed into the wrong control shows up there and verification fails."""
    verify = next(s for s in definition().steps if s.id == "verify_registration")
    wrong = {"input": {}, "steps": {"readback": {"output": {"existing": {"status": "conflict", "matches": 1, "registration_id": "REG-100001", "diff": ["company"]}}}}}
    assert not all(evaluate(c, wrong) for c in verify.checks)
