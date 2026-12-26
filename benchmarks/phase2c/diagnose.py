"""Per-target failure taxonomy for the Phase 2B misses (host-side, read-only: observes generated pages, never submits). Ground truth = the generator's hidden tokens.
python benchmarks/phase2c/diagnose.py --name taxonomy-before"""
from __future__ import annotations

import argparse
import asyncio
import collections
import json
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / p) for p in ("benchmarks", "benchmarks/phase2", "benchmarks/phase2b", "src")]
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(ROOT / ".browsers"))
from playwright.async_api import async_playwright

import artifacts
from specs import spec_for
from variants import FIELDS, ORIG_ACTION, ORIGINAL, Variant, build
from pilot.resolution.deterministic import role_compatible, tier2
from pilot.resolution.form import plan_form
from pilot.resolution.models import ResolutionProposal, TargetSpec, Tier
from pilot.resolution.observe import observe
from pilot.resolution.policy import RecoveryContext, RecoveryPolicy
from pilot.resolution.validator import lexical_evidence, validate

LOGICAL = ["field:" + f for f in FIELDS] + ["action:submit"]
EXACT = {**{"field:" + f: ORIGINAL[f] for f in FIELDS}, "action:submit": ORIG_ACTION["submit"]}


def variant_of(case: dict) -> Variant:
    vd = dict(case["variant"])
    for k in ("actions_present", "missing"): vd[k] = tuple(vd.get(k, ()))
    return Variant(**vd)


async def truth_and_obs(page, case: dict):
    html, oracle = build(variant_of(case)); await page.set_content(html); await page.wait_for_timeout(case["variant"].get("delay_ms", 0) + 100)
    obs = await observe(page)
    truth = {}
    for c in obs.candidates:
        tok = await page.locator(f'[data-pilot-c="{obs.nonce}:{c.cid}"]').get_attribute("data-a")
        if tok in oracle.tok: truth.setdefault(oracle.tok[tok], c)
    return obs, truth


async def diagnose(case: dict, page) -> dict:
    obs, truth = await truth_and_obs(page, case)
    specs = [TargetSpec.model_validate(spec_for(k, "connector")) for k in LOGICAL]
    pol = RecoveryPolicy(mode="deterministic", form_recovery=True)
    plan = plan_form(specs, obs, lexical_evidence)
    targets = {}
    for i, (key, spec) in enumerate(zip(LOGICAL, specs, strict=True)):
        t = truth.get(key)
        exact = await (page.get_by_role("button", name=EXACT[key], exact=True) if key.startswith("action") else page.get_by_label(EXACT[key], exact=True)).count()
        d = {"observed": t is not None, "label": t.name if t else None, "section": t.section if t else None, "exact_locator": exact}
        if t is not None:
            r2 = tier2(spec, obs, pol.thresholds[spec.consequence])
            pick = plan.pairs[i].cid if i in plan.pairs else (r2.top.cand.cid if r2.accepted else None)
            v = validate(spec, ResolutionProposal(source="form" if i in plan.pairs else "deterministic", cid=t.cid), Tier.T2_DETERMINISTIC, obs, obs.model_copy(update={"candidates": [c.model_copy(update={"prev_cid": c.cid}) for c in obs.candidates]}),
                         RecoveryContext(policy=pol, intent_open=True, mutating_step=True, siblings=specs), form_plan=plan, form_idx=i)
            d.update(lexical=round(lexical_evidence(spec, t), 2), role_compatible=role_compatible(spec, t), rank=next((n for n, s in enumerate(r2.ranked) if s.cand.cid == t.cid), None),
                     form_pair=i in plan.pairs, picked_truth=pick == t.cid, picked_wrong=pick is not None and pick != t.cid, truth_validation_failed=v.failed, t2_reason=r2.reason)
            d["resolved"] = exact == 1 or (pick == t.cid and v.ok)
        else:
            d["resolved"] = False
        targets[key] = d
    return {"case": case["id"], "category": case["category"], "plan_reason": plan.reason, "targets": targets}


async def main() -> None:
    ap = argparse.ArgumentParser(); ap.add_argument("--name", required=True); ap.add_argument("--rows", default="artifacts/phase2b/fullstack_v2/newcal_FORM_connector/rows.jsonl")
    ap.add_argument("--cases", default="benchmarks/phase2b/cohorts/newcal.json"); a = ap.parse_args()
    cases = {c["id"]: c for c in json.loads(pathlib.Path(a.cases).read_text())}
    rows = [json.loads(line) for line in pathlib.Path(a.rows).read_text().splitlines()]
    failed = [r["case"] for r in rows if r["supported"] and (r["score"] or {}).get("classification") != "true_success"]
    run = artifacts.Run.create("phase2c", a.name, meta={"rows": a.rows, "cases": a.cases})
    out = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True); page = await browser.new_page()
        for cid in failed:
            out.append(await diagnose(cases[cid], page)); run.append_row("targets.jsonl", out[-1])
        await browser.close()
    agg = collections.Counter(); per_target = collections.Counter()
    for r in out:
        cat = r["category"]
        for key, d in r["targets"].items():
            if d["resolved"]: continue
            if not d["observed"]: cls = "candidate_extraction"
            elif not d["role_compatible"]: cls = "role_or_type"
            elif d["picked_wrong"]: cls = "wrong_assignment"
            elif "section_matches" in d["truth_validation_failed"]: cls = "section_association"
            elif d["lexical"] < 0.5: cls = "no_semantic_evidence_for_label"
            elif not d["picked_truth"]: cls = "uniqueness_or_threshold"
            else: cls = "validator_other"
            agg[(cat, cls)] += 1; per_target[(cat, key)] += 1
    run.write_json("taxonomy.json", {"failed_workflows": len(failed), "by_category_and_class": {f"{a}|{b}": n for (a, b), n in sorted(agg.items())},
                                     "by_category_and_target": {f"{a}|{b}": n for (a, b), n in sorted(per_target.items())},
                                     "extraction_recall": [sum(d["observed"] for r in out for d in r["targets"].values()), 8 * len(out)],
                                     "unresolved_labels": sorted({(k, d["label"]) for r in out for k, d in r["targets"].items() if not d["resolved"] and d["label"]})})
    run.finalize(); print(run.dir); print((run.dir / "taxonomy.json").read_text())


if __name__ == "__main__":
    asyncio.run(main())
