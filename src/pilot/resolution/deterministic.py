"""Tier 2: interpretable deterministic scoring of observed candidates against a TargetSpec."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .models import ElementCandidate, PageObservation, TargetSpec
from .policy import Thresholds
from .text import SENSITIVE_CLASSES, coverage, lex, norm, token_weights, verb_classes

ACTION_ROLES = {"click": {"button", "link", "menuitem", "tab"}, "fill": {"textbox"}, "select": {"combobox", "listbox"}, "read": {"textbox", "button", "link", "combobox", "generic"}}
NON_TEXT_TYPES = {"checkbox", "radio", "button", "submit", "reset", "image", "file", "hidden", "range", "color"}
W = {"name": 0.55, "attr": 0.05, "section": 0.22, "neighbors": 0.10, "type": 0.08, "business": 0.10}


def role_compatible(spec: TargetSpec, c: ElementCandidate) -> bool:
    if c.role not in ACTION_ROLES[spec.action]: return False
    if spec.action == "fill" and (c.tag not in ("input", "textarea") or c.input_type in NON_TEXT_TYPES): return False
    if spec.action == "click":                       # control type must agree: a link is not a button and vice versa
        want = {"button": {"button"}, "link": {"link", "menuitem", "tab"}}.get(spec.control, ACTION_ROLES["click"])
        if c.role not in want: return False
    return True


def actionable(spec: TargetSpec, c: ElementCandidate, obs: PageObservation) -> bool:
    if not (c.visible and c.enabled): return False
    if spec.action in ("fill", "select") and c.readonly: return False
    if obs.modal_open and not c.in_modal: return False
    if spec.business_object and norm(spec.business_object) not in norm(c.context): return False      # the business identifier gates candidacy: a control that is not in the target record's row is not a candidate
    return True


def refs(spec: TargetSpec) -> list[str]:
    r = list(spec.names) + list(spec.aliases) + [spec.purpose]
    if spec.field: r.insert(0, spec.field)
    return [x for x in r if x]


def cand_texts(c: ElementCandidate) -> list[str]:
    return [t for t in (c.label, c.name, c.text, c.placeholder) if t]


def weights_for(spec: TargetSpec, obs: PageObservation) -> dict:
    return token_weights([cand_texts(c) for c in obs.candidates], refs(spec))


def verb_conflict(spec: TargetSpec, c: ElementCandidate) -> tuple[bool, set]:
    """(contradiction, unauthorised sensitive classes) between the candidate's verb classes and the authorised action's."""
    sc = set().union(*(verb_classes(r) for r in refs(spec))) if refs(spec) else set(); cc = set().union(*(verb_classes(x) for x in cand_texts(c))) if cand_texts(c) else set()
    req = sc & SENSITIVE_CLASSES          # a sensitive authorised verb must be carried by the candidate; sharing a benign class (CREATE) is not enough
    return (bool(sc and cc and (not (sc & cc) or (req and not (req & cc)))) or bool(req and not cc), (cc & SENSITIVE_CLASSES) - sc)


def name_sim(spec: TargetSpec, c: ElementCandidate, w: dict | None = None) -> float:
    best = 0.0
    for r in refs(spec):
        for t in cand_texts(c):
            best = max(best, lex(r, t) if w is None else min(lex(r, t), 0.5 + coverage(r, t, w=w) / 2), 0.85 * coverage(r, t, w=w))
    return best


@dataclass
class Scored:
    cand: ElementCandidate
    score: float
    parts: dict = field(default_factory=dict)
    flags: list = field(default_factory=list)


def readable_identifiers(attrs: dict) -> str:
    """Word-like stems of id / name attributes. Generated identifiers (hex, hashes, interleaved digits) are dropped: fuzzy-matching them is noise that differs on every page load."""
    out = []
    for value in attrs.values():
        for tok in re.split(r"[^a-z0-9]+", re.sub(r"(?<=[a-z])(?=[A-Z])", " ", value or "").lower()):
            m = re.fullmatch(r"([a-z]{3,})\d*", tok)
            if m and not re.fullmatch(r"[a-z]?[a-f]+", m.group(1)): out.append(m.group(1))
    return " ".join(out)


def score_candidate(spec: TargetSpec, c: ElementCandidate, w: dict | None = None) -> Scored:
    parts: dict[str, float] = {"name": name_sim(spec, c, w)}
    flags: list[str] = []
    ids = readable_identifiers(c.attrs)
    if ids and spec.names + [spec.field or ""]: parts["attr"] = max((lex(r, ids) for r in (spec.names + ([spec.field] if spec.field else [])) if r), default=0.0)
    if spec.section: parts["section"] = max(lex(spec.section, c.section), coverage(spec.section, c.section))
    if spec.neighbors:
        nb = c.neighbors or [""]
        parts["neighbors"] = sum(max(lex(e, n) for n in nb) for e in spec.neighbors) / len(spec.neighbors)
    if spec.input_type: parts["type"] = 1.0 if c.input_type == spec.input_type else 0.0
    if spec.business_object: parts["business"] = 1.0 if norm(spec.business_object) in norm(c.context) else 0.0
    wsum = sum(W[k] for k in parts); s = sum(parts[k] * W[k] for k in parts) / wsum
    clash, extra = verb_conflict(spec, c)
    if clash or extra: s *= 0.3; flags.append("verb:" + ",".join(sorted(extra)) + ("!class" if clash else ""))
    for mn in spec.must_not:
        if any(lex(mn, t) >= 0.8 or coverage(mn, t) >= 0.99 for t in cand_texts(c)): s *= 0.2; flags.append(f"must_not:{mn[:20]}"); break
    return Scored(c, round(s, 4), {k: round(v, 3) for k, v in parts.items()}, flags)


@dataclass
class Tier2Result:
    ranked: list[Scored]                      # gate-passing candidates, best first
    top: Scored | None
    margin: float
    accepted: bool
    reason: str


def tier2(spec: TargetSpec, obs: PageObservation, th: Thresholds) -> Tier2Result:
    pool = [c for c in obs.candidates if role_compatible(spec, c) and actionable(spec, c, obs)]
    w = weights_for(spec, obs); ranked = sorted((score_candidate(spec, c, w) for c in pool), key=lambda s: -s.score)
    if not ranked: return Tier2Result([], None, 0.0, False, "no compatible actionable candidate")
    s1 = ranked[0].score; s2 = ranked[1].score if len(ranked) > 1 else 0.0
    margin = s1 - s2
    if s1 < th.accept_score: return Tier2Result(ranked, ranked[0], margin, False, f"best score {s1:.2f} < {th.accept_score}")
    if margin < th.accept_margin: return Tier2Result(ranked, ranked[0], margin, False, f"margin {margin:.2f} < {th.accept_margin} (ambiguous)")
    return Tier2Result(ranked, ranked[0], margin, True, "accepted")
