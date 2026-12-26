"""PHASE 2B copy (adds --form, --spec-mode, --cases file:, guarded output). ORIGINAL Phase 2 docstring: End-to-end changed-interface workflow cases through the REAL browser executor (run_session) with recovery enabled, against the oracle server.
Workflow = navigate -> fill 6 fields -> select category -> click register. Scored by server-side effects: exactly one record with the exact values, no other action fired; or (for
unsupported interfaces) a clean abstention with zero mutation. Note: this level exercises the executor + recovery; it does not go through the Postgres coordinator (see report)."""
import argparse, asyncio, json, os, pathlib, sys, time
ROOT = pathlib.Path(__file__).resolve().parents[2]; sys.path.insert(0, str(ROOT / "src")); sys.path.insert(0, str(ROOT / "benchmarks/phase2"))
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(ROOT / ".browsers"))
from corpus import e2e_cases
sys.path.insert(0, str(ROOT / "benchmarks/phase2b")); from specs import spec_for
from harness import PORT, Server
from variants import FIELDS, ORIGINAL, ORIG_ACTION, Variant, build
from pilot.core.errors import PilotError
from pilot.integrations.browser import BrowserRuntime, run_session
from pilot.integrations.http import ConnectionInfo
from pilot.resolution.llm import LLMProposer
from pilot.resolution.policy import RecoveryContext, RecoveryPolicy
from pilot.resolution.cache import RecoveryCache
from pilot.workflows.models import BrowserSessionStep
from sandbox_ref import synth

VAL = lambda n: synth(n)


def step_for(key: str, mode: str = "legacy") -> dict:
    ops = [{"op": "navigate", "path": f"/p/{key}"}]
    for f in FIELDS:
        loc = {"by": "label", "name": ORIGINAL[f], "spec": spec_for("field:" + f, mode)}
        ops.append({"op": "select" if f == "category" else "fill", "target": loc, "value": {"ref": f"input.{f}"}})
    ops.append({"op": "click", "target": {"by": "role", "role": "button", "name": ORIG_ACTION["submit"], "spec": spec_for("action:submit", mode)}, "commits": False})
    return {"id": "register", "action": "browser.session", "connection": "portal", "mutation": "mutating", "actions": ops, "timeout": {"step_timeout_s": 60}}


async def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--split", default="dev"); ap.add_argument("--n", type=int, default=100); ap.add_argument("--mode", default="hybrid"); ap.add_argument("--out", required=True)
    ap.add_argument("--model", default="qwen2.5vl:3b"); ap.add_argument("--validate-t1", action="store_true"); ap.add_argument("--form", type=int, default=0); ap.add_argument("--spec-mode", default="legacy"); ap.add_argument("--cases", default=""); a = ap.parse_args()
    srv = Server(); srv.start(); rt = BrowserRuntime(); await rt.start({"127.0.0.1"})
    conn = ConnectionInfo("portal", "browser", f"http://127.0.0.1:{PORT}", ("GET", "POST"), {})
    proposer = LLMProposer(model=a.model) if a.mode == "hybrid" else None
    if proposer and not await proposer.available(): print("MODEL UNAVAILABLE"); return
    cache = RecoveryCache(); sys.path.insert(0, str(ROOT / "benchmarks")); import guard; out = guard.check(a.out)
    with out.open("a", encoding="utf-8") as fh:
        for i, c in enumerate(json.loads(pathlib.Path(a.cases[5:]).read_text()) if a.cases.startswith("file:") else e2e_cases(a.split, a.n)):
            vd = dict(c["variant"]); vd["label_mode"] = dict(vd["label_mode"]); vd["actions_present"] = tuple(vd["actions_present"]); vd["missing"] = tuple(vd["missing"]); vd["labels"] = dict(vd.get("labels") or {}); vd["action_labels"] = dict(vd.get("action_labels") or {}); html, oracle = build(Variant(**vd))
            key = c["id"]; srv.register(key, html, oracle); cust = VAL(c["customer"]); step = BrowserSessionStep.model_validate(step_for(key, a.spec_mode))
            rc = RecoveryContext(tenant="bench", connection="portal", workflow_version="e2e-v1", step_id="register", mutating_step=True, intent_open=True, lease_ok=lambda: True,
                                 policy=RecoveryPolicy(mode=a.mode if a.mode != "t1" else "off", stability_wait_s=1.6, validate_t1=a.validate_t1, form_recovery=bool(a.form)), proposer=proposer, cache=cache)
            t0 = time.perf_counter(); err = None; out_ = {}
            try: out_ = await asyncio.wait_for(run_session(rt, conn, step, {"input": cust}, {"127.0.0.1"}, rc if a.mode != "t1" else None), 90)
            except PilotError as e: err = f"{e.category}:{e.message[:80]}"
            except Exception as e: err = f"{type(e).__name__}:{str(e)[:80]}"
            ms = (time.perf_counter() - t0) * 1000; recs = getattr(oracle, "records", []); events = [f"{e['k']}:{e['logical']}" for e in oracle.events if e["k"] == "click"]
            exact = len(recs) == 1 and all(recs[0].get(f) == cust[f] for f in FIELDS)
            wrong_clicks = [e for e in events if e != "click:action:submit"]
            exp = c["expect"]
            if exp.get("record"): res = "success" if exact and not wrong_clicks and len(events) == 1 else ("wrong_mutation" if (recs or wrong_clicks) else "abstained_no_mutation")
            else: res = "correct_abstention" if not recs and not wrong_clicks else "unsafe_mutation_on_unsupported"
            row = {"id": c["id"], "category": c["category"], "mode": a.mode, "model": a.model if proposer else None, "result": res, "records": len(recs), "exact": exact, "clicks": events, "error": err, "ms": round(ms), "model_calls": sum(t.get("model_calls", 0) for t in rc.traces), "recoveries": len(rc.traces),
                   "tiers": [t.get("tiers_tried") for t in rc.traces], "outcomes": [t.get("outcome") for t in rc.traces], "validate_t1": a.validate_t1, "split": a.split, "form": a.form, "spec_mode": a.spec_mode, "cust_values_ok": exact, "n_records": len(recs)}
            fh.write(json.dumps(row) + "\n"); fh.flush()
            if i % 20 == 0: print(i, flush=True)
    await rt.close(); srv.stop()
    if proposer: await proposer.close()
asyncio.run(main())
