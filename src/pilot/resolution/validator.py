"""Independent target validation (the central Phase 2 safety component).
Pure function over (spec, proposal, observation-at-proposal-time, FRESH observation, context). It re-derives evidence with its own rules (token coverage, structural
uniqueness, section / business-object context) rather than trusting the proposer's score, and it is never called with a model's confidence."""
from __future__ import annotations

from .deterministic import actionable, cand_texts, refs, role_compatible, verb_conflict, weights_for
from .identity import is_identity
from .mapping import ApprovedMapping, descriptor, form_fingerprint
from .models import Consequence, ElementCandidate, PageObservation, ResolutionProposal, TargetSpec, Tier, ValidationCheck, ValidationResult
from .policy import RecoveryContext
from .text import coverage, lex, norm, toks, verb_classes

LEX_MIN = 0.5


def lexical_evidence(spec: TargetSpec, c: ElementCandidate, w: dict | None = None) -> float:
    """Validator-side lexical evidence in [0,1]: best page-IDF-weighted token coverage of the authorised purpose / names / field by the candidate's own labels."""
    return max((max(coverage(r, t, w=w), 0.9 * min(lex(r, t), 0.5 + coverage(r, t, w=w) / 2)) for r in refs(spec) for t in cand_texts(c)), default=0.0)


def section_ok(spec: TargetSpec, c: ElementCandidate) -> bool:
    if not spec.section: return True
    return coverage(spec.section, c.section) >= 0.6 or lex(spec.section, c.section) >= 0.6


def validate(spec: TargetSpec, proposal: ResolutionProposal, tier: Tier, before: PageObservation, fresh: PageObservation, ctx: RecoveryContext, *, uncovered: tuple[bool, str] = (True, ""),
             form_plan=None, form_idx: int = -1, taken_by_others: frozenset | set = frozenset(), mapping: ApprovedMapping | None = None) -> ValidationResult:
    cons = spec.consequence; checks: list[ValidationCheck] = []
    add = lambda n, ok, d="": checks.append(ValidationCheck(name=n, passed=bool(ok), detail=str(d)[:120]))
    add("tier_authorised", tier in spec.allowed_tiers and ctx.policy.tier_allowed(tier, cons) if tier != Tier.T1_LOCATOR else True, tier.value)
    if cons == Consequence.CONSEQUENTIAL:
        add("intent_open_for_mutation", (not ctx.mutating_step) or ctx.intent_open, "operation intent must be IN_FLIGHT before a consequential action")
        add("lease_valid", ctx.lease_ok is None or ctx.lease_ok(), "lease ownership re-checked immediately before action")
        add("section_declared", bool(spec.section), "consequential recovery requires a declared section")
    cid = proposal.cid
    old = next((c for c in before.candidates if c.cid == cid), None)
    add("candidate_in_observation", old is not None, cid)
    if old is None: return ValidationResult(ok=False, checks=checks)
    live = next((c for c in fresh.candidates if c.prev_cid == cid), None)
    add("candidate_live", live is not None, "tagged element still present on the live page")
    if live is None: return ValidationResult(ok=False, checks=checks)
    add("fingerprint_unchanged", live.fp.full == old.fp.full, "name/role/structure unchanged since observation")
    if cons == Consequence.CONSEQUENTIAL: add("page_unchanged", fresh.page_fp == before.page_fp, "whole-page candidate set identical to the observation")
    elif cons == Consequence.MODERATE:
        grp = lambda o, f: sorted(x.fp.full for x in o.candidates if x.form == f and f >= 0)
        add("form_unchanged", grp(before, old.form) == grp(fresh, live.form), "candidates of the target's form unchanged")
    add("role_compatible", role_compatible(spec, live), f"{live.role}/{live.tag}/{live.input_type}")
    add("actionable", actionable(spec, live, fresh), f"visible={live.visible} enabled={live.enabled} readonly={live.readonly} modal={fresh.modal_open}")
    if spec.action in ("click", "fill", "select"): add("not_covered", uncovered[0], uncovered[1])
    form_ok = False
    if proposal.source == "form":
        fp = form_plan.pairs.get(form_idx) if form_plan is not None else None
        form_ok = fp is not None and fp.cid == live.cid and bool(fp.sources) and cons != Consequence.CONSEQUENTIAL
        add("form_assignment_confirmed", form_ok, f"fresh-observation plan: {fp.sources if fp else None} regret={fp.regret if fp else None}")
    if taken_by_others: add("one_to_one", cid not in taken_by_others, "control already assigned to another authorised field")
    mapped = False
    if proposal.source == "mapping":                  # operator approval replaces NAME / SECTION evidence only; every other check still applies
        mapped = mapping is not None and descriptor(live) == mapping.descriptor and form_fingerprint(fresh, live.form) == mapping.form_fp
        add("mapping_scope_current", mapped, "control and whole form still equal the approved mapping")
    sec = section_ok(spec, live)
    W_ = weights_for(spec, fresh); lexv = lexical_evidence(spec, live, W_); lex_ok = lexv >= LEX_MIN
    field_action = spec.action in ("fill", "select")
    identity = field_action and is_identity(spec, live, fresh)
    if field_action and ctx.policy.semantic_identity: add("semantic_identity", identity or mapped, f"label {live.name[:40]!r} is not a configured name of this field")
    # section must match for consequential actions; for lower-risk actions a renamed container is tolerated only when independent semantic evidence is strong (and the competitor check below passes)
    add("section_matches", sec or mapped or (cons != Consequence.CONSEQUENTIAL and (lex_ok or identity)), f"{live.section[:40]!r} vs {spec.section!r}")
    clash, bad = verb_conflict(spec, live)
    add("no_unauthorised_semantics", not bad and not clash, ",".join(sorted(bad)) + (" verb-class contradiction" if clash else ""))
    bad_mn = [m for m in spec.must_not if any(coverage(m, t) >= 0.99 or lex(m, t) >= 0.8 for t in cand_texts(live))]
    add("must_not_clear", not bad_mn, ",".join(bad_mn))
    if spec.business_object: add("business_object_in_context", norm(spec.business_object) in norm(live.context), "target row/section must mention the business identifier")
    sc = set().union(*(verb_classes(r) for r in refs(spec))) if refs(spec) else set(); cc = set().union(*(verb_classes(t) for t in cand_texts(live))) if cand_texts(live) else set()
    class_ok = bool(sc & cc) and lexv >= 0.3            # same authorised verb class plus some lexical overlap (e.g. "Create customer" for "Register customer")
    # distinctive evidence: when several targets of one step exist, the candidate must carry a token that distinguishes THIS target from its siblings (or be structurally unique)
    sib_tokens = {t for sb in ctx.siblings if sb != spec for r in refs(sb) for t in toks(r)}
    distinct = {t for r in refs(spec) for t in toks(r)} - sib_tokens
    dist_ok = (not ctx.siblings) or (not distinct) or any(coverage(t, x) >= 0.85 for t in distinct for x in cand_texts(live)) or identity or class_ok or mapped
    if cons == Consequence.CONSEQUENTIAL: add("semantic_evidence", lex_ok or class_ok or mapped, f"lexical coverage {lexv:.2f}, class_ok={class_ok}, mapped={mapped} (structural-only evidence is not accepted for consequential actions)")
    else: add("semantic_evidence", lex_ok or class_ok or identity or mapped, f"lexical {lexv:.2f}, class_ok={class_ok}, identity={identity}, mapped={mapped}")
    add("distinctive_evidence", dist_ok, f"distinctive tokens {sorted(distinct)[:4]}")
    th = ctx.policy.thresholds[cons]
    claimed = []
    for sib in ctx.siblings:                                   # one-to-one assignment: a control that clearly belongs to another target of the same step is not ours
        if sib == spec or not role_compatible(sib, live): continue            # a control can only be claimed by a sibling target that could actually act on it (a text field cannot claim a button)
        sv = lexical_evidence(sib, live, weights_for(sib, fresh))
        if sv >= LEX_MIN and sv > lexv + 0.08: claimed.append((sib.purpose[:24], round(sv, 2)))
    add("not_claimed_by_sibling_target", (not claimed) or form_ok or identity or mapped, f"{claimed[:2]}")
    comp: list[tuple[str, object]] = []
    for x in fresh.candidates:
        if x.cid == live.cid or not (role_compatible(spec, x) and actionable(spec, x, fresh) and (section_ok(spec, x) or not sec)): continue
        if spec.business_object and norm(spec.business_object) not in norm(x.context): continue
        if field_action and ctx.policy.semantic_identity:                                             # only another control with the same identity is an equivalent
            if is_identity(spec, x, fresh): comp.append((x.cid, "identity"))
            continue
        xv = lexical_evidence(spec, x, W_); xc, xb = verb_conflict(spec, x)
        if xv >= LEX_MIN and xv >= lexv - th.competitor_delta and not (xb or xc): comp.append((x.cid, round(xv, 2)))
    if (form_ok or mapped) and cons != Consequence.CONSEQUENTIAL: comp = []                             # uniqueness proven by the one-to-one assignment or the mapping
    if mapped: comp = []                                                                                # an operator chose this control; descriptor uniqueness was checked
    add("no_equivalent_competitor", not comp, f"competitors {comp[:3]}")
    if fresh.truncated: add("observation_complete", cons != Consequence.CONSEQUENTIAL, "observation was truncated; consequential actions require a complete observation")
    return ValidationResult(ok=all(c.passed for c in checks), checks=checks)
