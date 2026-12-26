"""Operator-approved field mappings: pure functions (no I/O). A mapping authorises ONE association between a business field and ONE observed control, inside ONE
unchanged form. It does not authorise any other action: the independent validator still applies every safety check."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Optional

from .deterministic import actionable, role_compatible, verb_conflict
from .form import kind_of, spec_kinds
from .identity import is_identity, primary_label
from .models import ElementCandidate, PageObservation, TargetSpec
from .text import coverage, lex, norm


def canonical_field(spec: TargetSpec) -> str:
    return "_".join(norm(spec.field or spec.purpose).split())[:80]


def descriptor(c: ElementCandidate) -> dict:
    return {"tag": c.tag, "role": c.role, "input_type": c.input_type, "label": norm(primary_label(c)), "section": norm(c.section)}


def descriptor_key(d: dict) -> str:
    return hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()[:24]


def form_fingerprint(obs: PageObservation, form: int) -> str:
    """Order-independent, identifier-independent fingerprint of one form on one path. Any added, removed, relabelled or re-typed control changes it."""
    items = sorted(json.dumps(descriptor(c), sort_keys=True) for c in obs.candidates if c.form == form and c.visible)
    return hashlib.sha256(json.dumps([obs.path, items]).encode()).hexdigest()[:24]


@dataclass(frozen=True)
class ApprovedMapping:
    id: str
    version: int
    canonical_field: str
    action: str
    form_fp: str
    descriptor: dict


@dataclass(frozen=True)
class MappingLookup:
    candidate: Optional[ElementCandidate] = None
    mapping: Optional[ApprovedMapping] = None
    failure: str = ""           # set when mappings exist for this field but none can safely be applied
    stale: bool = False         # none was confirmed for this form: ordinary recovery applies, and the failure is reported only if that abstains


def lookup(spec: TargetSpec, obs: PageObservation, approved: list[ApprovedMapping]) -> Optional[MappingLookup]:
    """None: no mapping governs this target on this page (normal recovery applies). Otherwise exactly one live control, or a failure that requires the operator.
    A mapping is only ever applied inside the exact form it was confirmed on."""
    field = canonical_field(spec)
    mine = [m for m in approved if m.canonical_field == field and m.action == spec.action]
    if not mine: return None
    fps: dict[int, str] = {}
    fp = lambda c: fps.setdefault(c.form, form_fingerprint(obs, c.form))
    hits = []
    for m in mine:
        same_form = [c for c in obs.candidates if fp(c) == m.form_fp and descriptor(c) == m.descriptor]
        if len(same_form) > 1: return MappingLookup(failure="approved mapping matches several controls")
        hits += [(m, c) for c in same_form if role_compatible(spec, c) and actionable(spec, c, obs)]
    if not hits: return MappingLookup(failure="interface differs from the approved mapping scope; a new confirmation is required", stale=True)
    if len({c.cid for _, c in hits}) != 1: return MappingLookup(failure="conflicting approved mappings")
    m, c = hits[0]
    clash = [o for o in approved if (o.canonical_field, o.action) != (field, spec.action) and o.form_fp == m.form_fp and o.descriptor == m.descriptor]
    if clash: return MappingLookup(failure=f"conflicting mappings: the control is also mapped to {clash[0].canonical_field}")
    return MappingLookup(candidate=c, mapping=m)


def claimed_cids(spec: TargetSpec, obs: PageObservation, approved: list[ApprovedMapping]) -> set[str]:
    """Controls that approved mappings reserve for OTHER fields of the step."""
    field = canonical_field(spec)
    return {c.cid for m in approved if m.canonical_field != field for c in obs.candidates if descriptor(c) == m.descriptor and form_fingerprint(obs, c.form) == m.form_fp}


def refusal(spec: TargetSpec, c: ElementCandidate, obs: PageObservation, siblings: list[TargetSpec]) -> str:
    """Why an operator may NOT map this control to this field ('' = allowed). Catches mappings that are implausible on the evidence of the page itself."""
    if not primary_label(c): return "control has no accessible label"
    if not role_compatible(spec, c): return "incompatible control role"
    if spec.action in ("fill", "select") and kind_of(c) not in spec_kinds(spec): return f"incompatible control type {kind_of(c)}"
    others = [s for s in siblings if canonical_field(s) != canonical_field(spec) and s.action == spec.action and s.action != "click"]
    owner = next((s for s in others if is_identity(s, c, obs)), None)
    if owner is not None: return f"label identifies another field ({canonical_field(owner)})"
    if spec.action == "click":
        clash, extra = verb_conflict(spec, c)
        if clash or extra: return "control performs a different or sensitive action"
        texts = [t for t in (c.label, c.name, c.text) if t]
        if any(coverage(m, t) >= 0.99 or lex(m, t) >= 0.8 for m in spec.must_not for t in texts): return "control matches a prohibited action"
    return ""


def recovery_request(spec_list: list[TargetSpec], obs: PageObservation) -> list[dict]:
    """Survey of every target of a step that this page does not identify on its own: what an operator must decide, with sanitised candidates (no values)."""
    items = []
    for spec in spec_list:
        pool = [c for c in obs.candidates if role_compatible(spec, c) and actionable(spec, c, obs)]
        if spec.action in ("fill", "select"): pool = [c for c in pool if kind_of(c) in spec_kinds(spec)]
        if spec.action == "click":
            exact = [c for c in pool if norm(primary_label(c)) in {norm(n) for n in spec.names} and (not spec.section or coverage(spec.section, c.section) >= 0.6)]
        else:
            exact = [c for c in pool if is_identity(spec, c, obs)]
        if len(exact) == 1: continue
        fps: dict[int, str] = {}
        items.append({"canonical_field": canonical_field(spec), "action": spec.action, "consequence": str(spec.consequence),
                      "spec": spec.model_dump(mode="json"),
                      "reason": ("several controls carry this field's name" if exact else "no control on the page is identified as this field"),
                      "scope_fp": hashlib.sha256("|".join(sorted({form_fingerprint(obs, c.form) for c in pool})).encode()).hexdigest()[:24],
                      "candidates": [{"index": i, "descriptor": descriptor(c), "form_fp": fps.setdefault(c.form, form_fingerprint(obs, c.form)), "label": primary_label(c)[:80],
                                      "section": c.section[:80], "refused": refusal(spec, c, obs, spec_list)} for i, c in enumerate(pool)]})
    return items

