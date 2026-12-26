"""Password storage, permission model, approval binding and mapping semantics."""
import pytest

from pilot.approvals.binding import digest
from pilot.auth import passwords
from pilot.auth.permissions import permissions_for
from pilot.mappings.semantics import assess


def test_password_hash_is_salted_scrypt_and_verifies():
    a, b = passwords.hash_password("correct horse battery staple"), passwords.hash_password("correct horse battery staple")
    assert a != b and a.startswith("scrypt$32768$8$3$")
    assert passwords.verify("correct horse battery staple", a) and not passwords.verify("wrong horse battery staple", a)
    assert not passwords.verify("x", "not-a-hash")


@pytest.mark.parametrize("bad", ["short", "a" * 14, "x" * 129])
def test_password_length_bounds(bad):
    with pytest.raises(ValueError):
        passwords.hash_password(bad)


def test_roles_grant_only_what_they_name():
    assert "approval.decide" in permissions_for(["approver"])
    for role in ("administrator", "designer", "operator", "auditor", "integration"):
        assert "approval.decide" not in permissions_for([role]), role
    assert all(p.endswith(".read") for p in permissions_for(["auditor"]))
    assert permissions_for(["integration"]) == {"execution.submit"}
    assert permissions_for([]) == set() and permissions_for(["nonsense"]) == set()


def test_digest_changes_with_every_bound_element():
    base = dict(tenant="ta", workflow_version="v1", execution="e1", step="s", operation="api.request PUT /x", connector="c@1", connection="oms",
                connection_version=1, business_key="ORD-1", payload={"qty": 2, "a": "b"}, mappings=[], policy={"id": "p", "version": 1})
    d = digest(**base)
    assert d == digest(**{**base, "payload": {"a": "b", "qty": 2}})          # canonical: key order is irrelevant
    for key, value in dict(tenant="tb", workflow_version="v2", execution="e2", step="t", operation="api.request POST /x", connector="c@2", connection="o2",
                           connection_version=2, business_key="ORD-2", payload={"qty": 3, "a": "b"}, mappings=[{"id": "m"}], policy={"id": "p", "version": 2}).items():
        assert digest(**{**base, key: value}) != d, key


@pytest.mark.parametrize("field,label,section", [
    ("Email", "Notification email", "Customer details"), ("Full name", "Account nickname", "Customer details"),
    ("Company name", "Previous company", ""), ("Address", "Address", "Emergency contact"),
    ("Billing address", "Shipping address", ""), ("Order number", "Invoice number", ""), ("Customer account number", "Order number", "")])
def test_known_contradictions_are_rejected(field, label, section):
    assert assess(field, label, section)[0] == "conflict"


@pytest.mark.parametrize("field,label", [("Address", "Address (billing)"), ("Phone", "Secondary phone"), ("Address", "Shipping address")])
def test_unresolved_qualifiers_are_ambiguous(field, label):
    assert assess(field, label, "")[0] == "ambiguous"


@pytest.mark.parametrize("field,label", [("Email", "E-mail address"), ("Full name", "Customer name"), ("Company name", "Organisation"), ("External source identifier", "Source ID")])
def test_plain_synonyms_are_not_flagged(field, label):
    assert assess(field, label, "Customer details")[0] == "ok"


def test_policy_identity_changes_when_any_matching_policy_changes():
    from pilot.approvals.service import identity
    base = {"id": "a", "version": 1}
    assert identity(base) != identity({**base, "version": 2}) != identity({**base, "also": [{"id": "b", "version": 1}]})
    assert identity(base) == identity({**base, "also": []})


def test_mapped_preview_recognises_the_trace_the_resolver_actually_records():
    """Regression: the guard compared against 'resolved' while the resolver records Outcome.RESOLVED.value ('RESOLVED'), so it never fired."""
    from pilot.connectors.registry import mapped_commit_preview
    from pilot.resolution.models import Outcome, RecoveryTrace
    trace = RecoveryTrace(target="customer address", action="fill", consequence="MODERATE", outcome=Outcome.RESOLVED.value, chosen="Billing address",
                          mapping={"id": "m1", "version": 1, "failure": ""}).model_dump(mode="json")
    assert [p["control"] for p in mapped_commit_preview("legacy_portal@1", [trace])] == ["Billing address"]
