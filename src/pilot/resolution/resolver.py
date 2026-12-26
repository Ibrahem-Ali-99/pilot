"""Tiered resolver: T2 deterministic -> T3 local LLM (proposal only) -> independent validator -> RESOLVED | ABSTAIN | REVIEW_REQUIRED.
T1 (exact unique locator) lives in the browser executor and is tried first; this module runs only after T1 failed."""
from __future__ import annotations

import asyncio
import time

from playwright.async_api import Page

from .cache import RecoveryCache
from .deterministic import tier2
from .form import FormPlan, is_plannable, plan_form
from .identity import is_identity
from .mapping import MappingLookup, claimed_cids, lookup as mapping_lookup, recovery_request
from .models import Consequence, Outcome, PageObservation, RecoveryTrace, ResolutionDecision, ResolutionProposal, TargetSpec, Tier
from .observe import observe, uncovered
from .policy import RecoveryContext
from .validator import lexical_evidence, validate


def _short(spec: TargetSpec) -> str: return (spec.purpose or "")[:60]


async def _stable_observation(page: Page, wait_s: float) -> PageObservation:
    """Delayed / dynamic rendering: re-observe until two consecutive observations agree (bounded)."""
    obs = await observe(page); end = time.monotonic() + wait_s; settle = time.monotonic() + 0.3
    while time.monotonic() < end:
        await asyncio.sleep(0.25)
        nxt = await observe(page, prev_nonce=obs.nonce)
        if nxt.page_fp == obs.page_fp and obs.candidates and time.monotonic() > settle: return nxt
        if nxt.page_fp != obs.page_fp: settle = time.monotonic() + 0.3        # any change restarts a short settle window
        obs = nxt
    return obs


async def resolve(page: Page, spec: TargetSpec, ctx: RecoveryContext) -> ResolutionDecision:
    decision = await _resolve(page, spec, ctx)
    if decision.outcome != Outcome.RESOLVED and ctx.request_sink is not None and ctx.policy.mode != "off":
        obs = await observe(page)
        items = recovery_request(list(ctx.siblings) or [spec], obs)
        for it in items: it["evidence"] = {"failed_target": _short(spec), "failure": decision.reason[:160], "path": obs.path}
        if items: await ctx.request_sink(items)
    return decision


async def _resolve(page: Page, spec: TargetSpec, ctx: RecoveryContext) -> ResolutionDecision:
    pol, cons = ctx.policy, spec.consequence
    tr = RecoveryTrace(target=_short(spec), action=spec.action, consequence=cons.value)
    T = lambda: time.perf_counter()
    t_start = T()
    stale = ""                   # mappings exist for this target, none for this form

    def done(outcome: Outcome, tier: Tier, tag: str | None = None, reason: str = "") -> ResolutionDecision:
        if outcome != Outcome.RESOLVED and cons == Consequence.CONSEQUENTIAL and outcome == Outcome.ABSTAIN: outcome = Outcome.REVIEW_REQUIRED
        if stale and outcome != Outcome.RESOLVED: reason = f"{stale} (without a mapping: {reason})"
        tr.outcome = outcome.value; tr.reason = reason[:160]; tr.ms["total"] = round((T() - t_start) * 1000, 1); ctx.traces.append(tr.model_dump(mode="json"))
        return ResolutionDecision(outcome=outcome, tier=tier, cid=tag, trace=tr, reason=reason)

    if pol.mode == "off" or not pol.tier_allowed(Tier.T2_DETERMINISTIC, cons): return done(Outcome.ABSTAIN, Tier.T5_ABSTAIN, reason="recovery disabled")
    if cons == Consequence.CONSEQUENTIAL and not spec.section: return done(Outcome.ABSTAIN, Tier.T5_ABSTAIN, reason="consequential target without declared section")
    obs = await _stable_observation(page, pol.stability_wait_s)
    tr.candidates, tr.truncated = len(obs.candidates), obs.truncated
    th = pol.thresholds[cons]
    proposal: ResolutionProposal | None = None; tier = Tier.T5_ABSTAIN
    ckey = RecoveryCache.key(ctx.tenant, ctx.connection, ctx.workflow_version, ctx.step_id, ctx.op_index, spec, obs, pol.version) if ctx.cache else None

    # --- operator-approved mappings govern their field: exact current match, or stop (never fall back to guessing for a mapped field)
    approved = await ctx.mappings() if ctx.mappings is not None else []
    found: MappingLookup | None = mapping_lookup(spec, obs, approved) if approved else None
    if found is not None:
        tr.tiers_tried.append("MAPPING"); tr.mapping = {"id": found.mapping.id if found.mapping else None, "version": found.mapping.version if found.mapping else None, "failure": found.failure}
        if found.stale: stale, found = found.failure, None          # never worse off than a target that was never mapped
        elif found.failure: return done(Outcome.ABSTAIN, Tier.T5_ABSTAIN, reason=found.failure)
    if found is not None:
        assert found.candidate is not None          # no failure => exactly one live control
        proposal, tier = ResolutionProposal(source="mapping", cid=found.candidate.cid, reason="approved mapping"), Tier.T2_DETERMINISTIC

    # --- whole-form assignment (Phase 2B): all authorised fields of the step are matched together, one-to-one
    plan: FormPlan | None = None; fspecs: list[TargetSpec] = []; fidx = -1
    if proposal is None and pol.form_recovery and is_plannable(spec) and ctx.siblings:
        fspecs = list(ctx.siblings) if spec in ctx.siblings else list(ctx.siblings) + [spec]; fidx = fspecs.index(spec)
        t0 = T(); plan = plan_form(fspecs, obs, lexical_evidence); tr.tiers_tried.append("FORM"); tr.ms["form"] = round((T() - t0) * 1000, 1)
        tr.form = {"ok": plan.ok, "reason": plan.reason, "accepted": len(plan.pairs), "unresolved": len(plan.unresolved), "sources": plan.pairs[fidx].sources if fidx in plan.pairs else None, "regret": plan.pairs[fidx].regret if fidx in plan.pairs else None}
        if fidx in plan.pairs: proposal, tier = ResolutionProposal(source="form", cid=plan.pairs[fidx].cid, score=plan.pairs[fidx].score, reason="form assignment " + "+".join(plan.pairs[fidx].sources)), Tier.T2_DETERMINISTIC
    taken_by_others = {p.cid for i, p in plan.pairs.items() if i != fidx} if plan else set()
    if approved and found is None: taken_by_others |= claimed_cids(spec, obs, approved)

    # --- cache (descriptor re-matched on the current page; still fully validated below)
    if ctx.cache is not None and proposal is None:        # a deterministic form assignment already decided: the cache only serves targets the plan could not
        d = ctx.cache.get(ckey)
        if d is not None:
            hit = RecoveryCache.match(d, obs)
            if hit is not None: proposal, tier, tr.cache = ResolutionProposal(source="cache", cid=hit.cid, reason="cached descriptor"), Tier.T2_DETERMINISTIC, "hit"
            else: ctx.cache.invalidate(ckey); tr.cache = "invalidated"
            ctx.cache.hits += 1 if hit is not None else 0; ctx.cache.misses += 0 if hit is not None else 1
        else:
            ctx.cache.misses += 1; tr.cache = "miss"

    ranked = []
    if proposal is None:
        t0 = T(); r2 = tier2(spec, obs, th); ranked = r2.ranked; tr.tiers_tried.append(Tier.T2_DETERMINISTIC.value); tr.ms["t2"] = round((T() - t0) * 1000, 1)
        tr.t2 = {"accepted": r2.accepted, "top": r2.top.cand.cid if r2.top else None, "score": r2.top.score if r2.top else None, "margin": round(r2.margin, 3), "reason": r2.reason, "n": len(ranked)}
        own = [s for s in ranked if is_identity(spec, s.cand, obs) and s.cand.cid not in taken_by_others] if spec.action in ("fill", "select") and pol.semantic_identity else []
        if len(own) == 1: proposal, tier = ResolutionProposal(source="deterministic", cid=own[0].cand.cid, score=own[0].score, reason="semantic identity"), Tier.T2_DETERMINISTIC
        elif r2.accepted and r2.top is not None: proposal, tier = ResolutionProposal(source="deterministic", cid=r2.top.cand.cid, score=r2.top.score, margin=round(r2.margin, 3), reason="t2 accepted"), Tier.T2_DETERMINISTIC
        elif pol.tier_allowed(Tier.T3_LLM, cons) and Tier.T3_LLM in spec.allowed_tiers and ctx.proposer is not None:
            short = [s for s in ranked if s.score >= th.shortlist_floor and s.cand.cid not in taken_by_others][: pol.shortlist_k]       # controls already claimed by other fields are not offered to the model
            if short:
                tr.tiers_tried.append(Tier.T3_LLM.value)
                p, meta = await ctx.proposer.propose(spec, short)
                tr.model_calls += 1 if "error" not in meta or meta.get("error") in ("malformed_response", "unknown_candidate_id") else 0
                tr.t3 = {**meta, "cid": p.cid, "ambiguous": p.ambiguous}
                if p.cid is not None and not p.ambiguous: proposal, tier = p, Tier.T3_LLM
                elif p.cid is not None and p.ambiguous: return done(Outcome.ABSTAIN, Tier.T3_LLM, reason="model flagged ambiguity")
    if proposal is None or proposal.cid is None: return done(Outcome.ABSTAIN, Tier.T5_ABSTAIN, reason=(tr.t2 or {}).get("reason", "no proposal"))

    # --- independent validation against a FRESH observation taken now (stale identifiers can never authorise an action)
    t0 = T(); fresh = await observe(page, prev_nonce=obs.nonce)
    live = next((c for c in fresh.candidates if c.prev_cid == proposal.cid), None)
    cov = await uncovered(page, f"{fresh.nonce}:{live.cid}") if live is not None and spec.action in ("click", "fill", "select") else (True, "")
    fresh_plan = plan_form(fspecs, fresh, lexical_evidence) if (plan is not None and proposal.source == "form") else None       # independent re-derivation on the FRESH observation
    v = validate(spec, proposal, tier, obs, fresh, ctx, uncovered=cov, form_plan=fresh_plan, form_idx=fidx, taken_by_others=taken_by_others, mapping=found.mapping if found else None)
    tr.tiers_tried.append("VALIDATE"); tr.ms["validate"] = round((T() - t0) * 1000, 1)
    tr.validation = {"ok": v.ok, "failed": v.failed}
    if not v.ok:
        if ckey is not None: ctx.cache.invalidate(ckey)
        return done(Outcome.ABSTAIN, tier, reason="validator rejected: " + ",".join(v.failed))
    assert live is not None                      # the validator rejects a proposal that is no longer on the page
    if ckey is not None and proposal.source != "cache": ctx.cache.put(ckey, live)
    tr.chosen = live.name[:40]
    return done(Outcome.RESOLVED, tier, tag=f"{fresh.nonce}:{live.cid}", reason=proposal.source)


async def validate_existing(page: Page, spec: TargetSpec, ctx: RecoveryContext, loc) -> ResolutionDecision:
    """Zero-model check of a T1 (exact locator) hit: the same independent validator, applied to the element the exact locator selected."""
    tr = RecoveryTrace(target=_short(spec), action=spec.action, consequence=spec.consequence.value, tiers_tried=["T1_LOCATOR", "VALIDATE"])
    obs = await observe(page)
    tag = await loc.get_attribute("data-pilot-c")                       # observe() tagged every candidate, including the one T1 selected
    cid = tag.split(":", 1)[1] if tag and ":" in tag else None
    fresh = await observe(page, prev_nonce=obs.nonce)
    live = next((c for c in fresh.candidates if c.prev_cid == cid), None) if cid else None
    cov = await uncovered(page, f"{fresh.nonce}:{live.cid}") if live is not None else (True, "")
    v = validate(spec, ResolutionProposal(source="deterministic", cid=cid), Tier.T1_LOCATOR, obs, fresh, ctx, uncovered=cov)
    tr.validation = {"ok": v.ok, "failed": v.failed}; tr.outcome = Outcome.RESOLVED.value if v.ok else Outcome.ABSTAIN.value; ctx.traces.append(tr.model_dump(mode="json"))
    return ResolutionDecision(outcome=Outcome.RESOLVED if v.ok else Outcome.ABSTAIN, tier=Tier.T1_LOCATOR, cid=f"{fresh.nonce}:{live.cid}" if live else None, trace=tr, reason=",".join(v.failed))
