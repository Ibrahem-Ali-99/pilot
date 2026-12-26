"""Semantic identity of a form field (Phase 2C). Domain-agnostic: it only compares a control's own label with the phrases the workflow author / connector configured.

A control IS the field only if its accessible label (a) contains every word of one configured phrase (field, name or alias) and (b) contains no other word except
neutral form wording or words from the authorised purpose. An extra word is a different meaning until a person says otherwise:
"Shipping address" is not "address", "Emergency contact phone" is not "contact phone", "Company nickname" is not "company".
Control type, position, assignment completion and the absence of competitors are deliberately not evidence."""
from __future__ import annotations

import re
from collections import Counter

from rapidfuzz import fuzz

from .models import ElementCandidate, PageObservation, TargetSpec
from .text import norm, stem

FILLER = {"the", "a", "an", "of", "your", "please", "enter", "field"}
NEUTRAL = {"required", "optional", "mandatory", "primary", "main"}


def words(s: str) -> list[str]:
    s = re.sub(r"['’]s\b", "", s or "")
    s = re.sub(r"\be mail\b", "email", norm(s))
    return [stem(w) for w in s.split() if w not in FILLER]


def primary_label(c: ElementCandidate) -> str:
    return c.label or c.name or c.placeholder


def _in(word: str, pool: list[str]) -> bool:
    return any(word == p or fuzz.ratio(word, p) >= 85 for p in pool)


def label_is_field(spec: TargetSpec, label: str) -> bool:
    lab = words(label)
    if not lab: return False
    allowed = [*words(spec.purpose), *(stem(w) for w in NEUTRAL)]
    for phrase in ([spec.field] if spec.field else []) + spec.names + spec.aliases:
        ref = words(phrase)
        if ref and all(_in(r, lab) for r in ref) and all(_in(w, ref) or w in allowed for w in lab): return True
    return False


def nested_context_conflict(spec: TargetSpec, c: ElementCandidate, obs: PageObservation) -> bool:
    """The control sits in a differently-named group than the rest of its form (e.g. "Phone" inside "Emergency contact")."""
    first = lambda x: norm(x.section.split(" > ")[0])
    peers = [first(x) for x in obs.candidates if x.form == c.form and x.role in ("textbox", "combobox", "listbox")]
    if not peers: return False
    dominant = Counter(peers).most_common(1)[0][0]
    return first(c) != dominant and first(c) != norm(spec.section or "")


def is_identity(spec: TargetSpec, c: ElementCandidate, obs: PageObservation) -> bool:
    return label_is_field(spec, primary_label(c)) and not nested_context_conflict(spec, c, obs)
