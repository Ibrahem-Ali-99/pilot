"""Deterministic check for KNOWN contradictions between the business field a workflow means and the control an operator chose.
It can only reject what it knows: 'ok' is not evidence that a mapping is correct."""
from __future__ import annotations

import re

OPPOSED = [({"billing", "invoice"}, {"shipping", "delivery"}), ({"sender"}, {"recipient"}), ({"source"}, {"destination", "target"})]
NEVER_UNLESS_MEANT = {"notification", "notifications", "alert", "alerts", "nickname", "alias", "previous", "old", "former", "backup", "emergency", "password"}
UNCLEAR_UNLESS_MEANT = {"billing", "invoice", "shipping", "delivery", "secondary", "alternate", "alternative", "other", "internal", "personal", "cc"}
IDENTIFIER_KINDS = {"order", "invoice", "shipment", "tracking", "account", "purchase", "vendor", "supplier", "product", "ticket"}
IDENTIFIER_WORDS = {"number", "id", "identifier", "reference", "ref", "code"}


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+", text.lower()))


def assess(field: str, label: str, section: str = "") -> tuple[str, str]:
    """Returns ('conflict' | 'ambiguous' | 'ok', reason)."""
    meant, shown = _words(field), _words(label) | _words(section)
    for a, b in OPPOSED:
        if (meant & a and shown & b) or (meant & b and shown & a): return "conflict", "the control names the opposite of the intended field"
    if bad := (shown - meant) & NEVER_UNLESS_MEANT: return "conflict", f"the control is qualified as {sorted(bad)[0]!r}, which the field is not"
    if _words(label) & IDENTIFIER_WORDS and meant & IDENTIFIER_WORDS:
        want, got = meant & IDENTIFIER_KINDS, _words(label) & IDENTIFIER_KINDS
        if got and not (got & want): return "conflict", f"the control is a {sorted(got)[0]} identifier"
    if odd := (shown - meant) & UNCLEAR_UNLESS_MEANT: return "ambiguous", f"the control is qualified as {sorted(odd)[0]!r}"
    return "ok", ""
