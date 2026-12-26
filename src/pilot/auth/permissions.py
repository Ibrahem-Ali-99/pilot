"""Server-side permission model. Deny by default: a role grants exactly the permissions listed here."""
from __future__ import annotations

from collections.abc import Iterable

READS = {"execution.read", "workflow.read", "connection.read", "trigger.read", "mapping.read", "approval.read", "exception.read", "audit.read", "policy.read"}

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "administrator": {"user.manage", "connection.manage", "trigger.manage", "policy.manage", "execution.read", "workflow.read", "connection.read", "trigger.read", "audit.read", "policy.read"},
    "designer": {"workflow.publish", "workflow.read", "connection.read", "execution.read"},
    "operator": {"execution.submit", "execution.read", "execution.cancel", "workflow.read", "connection.read", "trigger.read", "mapping.read", "mapping.propose",
                 "approval.read", "exception.read", "exception.resolve", "policy.read"},
    "approver": {"approval.read", "approval.decide", "execution.read", "mapping.read", "mapping.decide", "exception.read", "policy.read"},
    "auditor": READS,
    "integration": {"execution.submit"},
}

HUMAN_ONLY = {"approval.decide", "user.manage"}          # never available to an API key, whatever roles it carries


def permissions_for(roles: Iterable[str]) -> set[str]:
    out: set[str] = set()
    for r in roles: out |= ROLE_PERMISSIONS.get(r, set())
    return out
