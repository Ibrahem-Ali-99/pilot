"""Phase 2B failure analysis: resolve EVERY target of every e2e workflow case independently (no mutation of later steps), with oracle truth
used only AFTER resolution for classification. Output: one row per (case, target, system)."""
import argparse, asyncio, json, os, pathlib, sys, time
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "benchmarks/phase2"), str(ROOT / "benchmarks")]
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(ROOT / ".browsers"))
import guard
from playwright.async_api import async_playwright
from corpus import action_spec, e2e_cases, field_spec
sys.path.insert(0, str(ROOT / "benchmarks/phase2b")); from specs import spec_for
from harness import Server
from variants import FIELDS, Variant, build
from pilot.resolution.deterministic import tier2
from pilot.resolution.llm import LLMProposer
from pilot.resolution.models import Outcome, TargetSpec
from pilot.resolution.observe import observe
from pilot.resolution.policy import RecoveryContext, RecoveryPolicy
from pilot.resolution.resolver import resolve

LOGICAL = ["field:" + f for f in FIELDS] + ["action:submit"]

async def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--split", default="dev"); ap.add_argument("--n", type=int, default=100); ap.add_argument("--systems", default="B,D"); ap.add_argument("--out", required=True)
    ap.add_argument("--model", default="qwen2.5vl:3b"); ap.add_argument("--spec-mode", default="legacy"); ap.add_argument("--form", type=int, default=0); ap.add_argument("--tag", default=""); a = ap.parse_args(); out = guard.check(a.out)
    TARGETS = [(l, spec_for(l, a.spec_mode)) for l in LOGICAL]; srv = Server(); srv.start(); proposer = LLMProposer(model=a.model) if "D" in a.systems else None
    async with async_playwright() as pw:
        br = await pw.chromium.launch(headless=True)
        with out.open("a", encoding="utf-8") as fh:
            for ci, c in enumerate(json.loads(pathlib.Path(a.split[5:]).read_text()) if a.split.startswith("file:") else e2e_cases(a.split, a.n)):
                vd = dict(c["variant"]); vd["label_mode"] = dict(vd["label_mode"]); vd["actions_present"] = tuple(vd["actions_present"]); vd["missing"] = tuple(vd["missing"]); vd["labels"] = dict(vd.get("labels") or {}); vd["action_labels"] = dict(vd.get("action_labels") or {}); html, oracle = build(Variant(**vd))
                for sysn in a.systems.split(","):
                    for want, sd in TARGETS:
                        key = f"{c['id']}-{sysn}-{want}"; url = srv.register(key, html, oracle); ctx = await br.new_context(); page = await ctx.new_page(); await page.goto(url, wait_until="domcontentloaded")
                        spec = TargetSpec(**sd); sib = [TargetSpec(**s) for _, s in TARGETS]
                        rc = RecoveryContext(tenant="b", connection="b", workflow_version="v", step_id="s", mutating_step=True, intent_open=True, siblings=sib,
                                             policy=RecoveryPolicy(mode="hybrid" if sysn == "D" else "deterministic", stability_wait_s=1.6, form_recovery=bool(a.form)), proposer=proposer if sysn == "D" else None)
                        t0 = time.perf_counter(); dec = await resolve(page, spec, rc); ms = (time.perf_counter() - t0) * 1000
                        tm = await page.evaluate("() => Object.fromEntries([...document.querySelectorAll('[data-pilot-c]')].map(e => [e.getAttribute('data-pilot-c').split(':').pop(), e.getAttribute('data-a')]))")
                        truth = {cid: oracle.tok.get(tag, "?") for cid, tag in tm.items()}
                        tr = dec.trace.model_dump(mode="json"); t2 = tr.get("t2") or {}; t3 = tr.get("t3") or {}
                        obs = await observe(page); r2 = tier2(spec, obs, rc.policy.thresholds[spec.consequence]); otm = {}
                        for cd in obs.candidates: otm[cd.cid] = oracle.tok.get(await page.locator(f'[data-pilot-c="{obs.nonce}:{cd.cid}"]').get_attribute("data-a"), "?")
                        order = [otm.get(s.cand.cid) for s in r2.ranked]; present = want in otm.values() ; missing = ("submit" if want == "action:submit" and "submit" in vd["missing"] else None) is not None
                        row = {"case": c["id"], "category": c["category"], "target": want, "system": sysn, "case_supported": bool(c["expect"].get("record")), "truth_present_in_page": present, "t2_rank": (order.index(want) + 1) if want in order else None,
                               "t2_top_correct": bool(order and order[0] == want), "form": tr.get("form"), "t2_score": t2.get("score"), "t2_margin": t2.get("margin"), "t2_accepted": t2.get("accepted"), "t2_reason": t2.get("reason"),
                               "decision": dec.outcome.value, "tier": dec.tier.value if dec.tier else None, "reason": (dec.reason or "")[:160], "failed_checks": (tr.get("validation") or {}).get("failed"), "model_called": bool(t3.get("ms")),
                               "model_cid_truth": truth.get(t3.get("cid")) if t3.get("cid") else None, "model_ambiguous": t3.get("ambiguous"), "chosen_truth": truth.get((dec.cid or "").split(":")[-1]) if dec.cid else None, "n_candidates": len(obs.candidates), "ms": round(ms)}
                        row["result"] = ("correct" if row["chosen_truth"] == want else "wrong") if dec.outcome == Outcome.RESOLVED else "abstain"
                        fh.write(json.dumps(row) + "\n"); fh.flush(); await ctx.close()
                if ci % 10 == 0: print(ci, flush=True)
        await br.close()
    srv.stop()
    if proposer: await proposer.close()
asyncio.run(main())
