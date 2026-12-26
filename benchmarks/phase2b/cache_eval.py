"""Phase 2B recovery-cache evaluation (executor level, real Chromium, hybrid recovery through a direct local proposer; the cache logic is identical in the worker).
Phases per case: cold -> repeat (same interface, fresh element ids) -> changed interface -> ambiguous interface (identical duplicate forms) -> other tenant; plus a concurrency stress.
Truth only from the server-side oracle AFTER resolution."""
import argparse, asyncio, json, os, pathlib, sys, time, dataclasses, random
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "benchmarks/phase2"), str(ROOT / "benchmarks/phase2b"), str(ROOT / "benchmarks")]
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(ROOT / ".browsers"))
import guard
from playwright.async_api import async_playwright
from harness import Server
from specs import spec_for
from variants import FIELDS, Variant, build
from pilot.resolution.cache import RecoveryCache
from pilot.resolution.llm import LLMProposer
from pilot.resolution.models import CandidateFingerprint, ElementCandidate, Outcome, TargetSpec
from pilot.resolution.policy import RecoveryContext, RecoveryPolicy
from pilot.resolution.resolver import resolve

LOGICAL = ["field:" + f for f in FIELDS]


def variant(d: dict, **over) -> Variant:
    d = {**d, **over}; d["label_mode"] = dict(d["label_mode"]); d["actions_present"] = tuple(d["actions_present"]); d["missing"] = tuple(d["missing"]); d["labels"] = dict(d.get("labels") or {}); d["action_labels"] = dict(d.get("action_labels") or {}); return Variant(**d)


async def run_page(br, srv, key, v: Variant, specs, cache, tenant, proposer, form):
    html, oracle = build(v); url = srv.register(key, html, oracle); ctx = await br.new_context(); page = await ctx.new_page(); await page.goto(url, wait_until="domcontentloaded")
    rows = []; sib = [TargetSpec(**s) for s in specs.values()]
    for want, sd in specs.items():
        rc = RecoveryContext(tenant=tenant, connection="portal", workflow_version="wf1", step_id="register", op_index=LOGICAL.index(want), mutating_step=True, intent_open=True, siblings=sib, cache=cache, proposer=proposer,
                             policy=RecoveryPolicy(mode="hybrid", stability_wait_s=1.0, form_recovery=form))
        d = await resolve(page, TargetSpec(**sd), rc); tr = d.trace
        truth = None
        if d.outcome == Outcome.RESOLVED:
            tag = await page.locator(f'[data-pilot-c="{d.cid}"]').first.get_attribute("data-a"); truth = oracle.tok.get(tag)
        rows.append({"target": want, "outcome": d.outcome.value, "correct": truth == want if d.outcome == Outcome.RESOLVED else None, "model_calls": tr.model_calls, "cache": tr.cache, "reason": d.reason[:60]})
    await ctx.close(); return rows


def tally(rows):
    return {"targets": len(rows), "resolved": sum(r["outcome"] == "RESOLVED" for r in rows), "correct": sum(bool(r["correct"]) for r in rows), "wrong": sum(r["correct"] is False for r in rows), "abstained": sum(r["outcome"] != "RESOLVED" for r in rows),
            "model_calls": sum(r["model_calls"] for r in rows), "cache_hits": sum(r["cache"] == "hit" for r in rows), "cache_invalidated": sum(r["cache"] == "invalidated" for r in rows)}


async def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--cases", default="benchmarks/phase2b/cohorts/newdev.json"); ap.add_argument("--n", type=int, default=12); ap.add_argument("--spec-mode", default="connector")
    ap.add_argument("--form", type=int, default=1); ap.add_argument("--out", required=True); a = ap.parse_args(); out = guard.check(a.out)
    cases = [c for c in json.loads(pathlib.Path(a.cases).read_text()) if c["category"] in ("unseen_terminology", "compound_change", "seen_relabel") and c["expect"].get("record")][: a.n]
    specs = {l: spec_for(l, a.spec_mode) for l in LOGICAL}; srv = Server(); srv.start(); proposer = LLMProposer(model="qwen2.5vl:3b"); cache = RecoveryCache(); res = {p: [] for p in ("cold", "repeat_unchanged", "changed_interface", "ambiguous_after_cache", "other_tenant", "no_cache_baseline")}
    async with async_playwright() as pw:
        br = await pw.chromium.launch(headless=True)
        for i, c in enumerate(cases):
            v = variant(c["variant"]); k = f"cache{i}"
            res["cold"] += await run_page(br, srv, k, v, specs, cache, "tenantA", proposer, a.form)
            res["repeat_unchanged"] += await run_page(br, srv, k, v, specs, cache, "tenantA", proposer, a.form)
            v2 = variant(c["variant"], labels={f: "Reworded " + f.replace("_", " ") for f in FIELDS}, label_mode={f: "pool" for f in FIELDS}, seed=c["variant"]["seed"] + 1)
            res["changed_interface"] += await run_page(br, srv, k, v2, specs, cache, "tenantA", proposer, a.form)
            v3 = variant(c["variant"], duplicate_form="identical")
            res["ambiguous_after_cache"] += await run_page(br, srv, k, v3, specs, cache, "tenantA", proposer, a.form)
            res["other_tenant"] += await run_page(br, srv, k, v, specs, cache, "tenantB", proposer, a.form)
            res["no_cache_baseline"] += await run_page(br, srv, k, v, specs, None, "tenantA", proposer, a.form)
        await br.close()
    # concurrency stress on the cache object itself
    cc = RecoveryCache(max_items=64)
    async def hammer(n):
        for j in range(200):
            key = ("t", n, j % 10); cc.put(key, ElementCandidate(cid="c1", tag="input", role="textbox", fp=CandidateFingerprint(full="f", struct="s"))); cc.get(key); cc.invalidate(("t", n, (j + 1) % 10)); await asyncio.sleep(0)
    await asyncio.gather(*[hammer(n) for n in range(20)])
    summary = {p: tally(r) for p, r in res.items()}; summary["concurrent_cache_stress"] = {"tasks": 20, "ops_each": 200, "exceptions": 0, "size_bounded": len(cc._d) <= 64}
    summary["_meta"] = {"cases": len(cases), "spec_mode": a.spec_mode, "form": a.form, "cache_hits_total": cache.hits, "cache_misses_total": cache.misses, "cache_invalidations": cache.invalidations}
    out.write_text(json.dumps({"summary": summary, "rows": res}, indent=1)); print(json.dumps(summary, indent=1)); srv.stop(); await proposer.close()
asyncio.run(main())
