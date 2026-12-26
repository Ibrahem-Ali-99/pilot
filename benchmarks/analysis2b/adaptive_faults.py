"""Recovery ON (FORM + connector specs) on changed interfaces under commit-uncertainty faults: lost confirmation, 503 before commit, worker killed right after the click,
and concurrent duplicate submissions. Pass criterion per case: at most ONE committed portal record and no wrong control activated; final state truthful."""
import json, os, pathlib, sys, time, uuid
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "benchmarks"), str(ROOT / "benchmarks/phase1"), str(ROOT / "benchmarks/phase2"), str(ROOT / "benchmarks/phase2b"), str(ROOT / "src")]
out = pathlib.Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=False); os.environ["PILOT_ARTIFACT_DIR"] = str(out)
import httpx, harness as h, run_benchmarks as rb, generate as G
from corpus import e2e_cases
from adaptive_workflow import workflow_id

ok_ids = {r["case"] for r in map(json.loads, open(ROOT / "artifacts/phase2b/fullstack/dev_FORM_connector/rows.jsonl")) if r["supported"] and (r["score"] or {}).get("classification") == "true_success"}
pool = [c for c in e2e_cases("dev", 100) if c["id"] in ok_ids]
plan = [("lose_confirmation", 6), ("unavailable", 6), ("kill_after_click", 4), ("concurrent_duplicate", 6)]
kill = {}; n = 0; jobs = []
for scen, k in plan:
    for _ in range(k):
        cid = f"SRC-{n + 1:04d}"; jobs.append((scen, cid, pool[n % len(pool)])); n += 1
        if scen == "kill_after_click": kill[cid] = "after_click:register"
rb.set_worker({"PILOT_RECOVERY": "deterministic", "PILOT_FORM_RECOVERY": "1", "PILOT_ENABLE_TEST_HOOKS": "1", "PILOT_TEST_KILL_PLAN": json.dumps(kill), "PILOT_LEASE_SECONDS": "6", "PILOT_HEARTBEAT_SECONDS": "2"})
h.reset({})
run_id = "af" + uuid.uuid4().hex[:6]; runs = []; ev = []
with httpx.Client(headers={"Authorization": f"Bearer {h.KEY['ta']}"}, timeout=30) as c:
    for scen, cid, cs in jobs:
        case_id = f"{run_id}-{scen}-{cid}"
        httpx.post(f"{h.PORTAL_ADMIN}/admin/variant", json={"case_id": case_id, "variant": cs["variant"]}, headers=h.ADM, timeout=20).raise_for_status()
        if scen in ("lose_confirmation", "unavailable"): httpx.post(f"{h.PORTAL_ADMIN}/admin/faults", json={"target": "portal_register", "key": cid, "fault": scen}, headers=h.ADM, timeout=20).raise_for_status()
        post = lambda key: c.post(f"{h.API}/v1/executions", json={"workflow_id": workflow_id("connector"), "input": {"customer_id": cid}, "idempotency_key": key}).json()
        ids = [post(f"{run_id}:{case_id}")["id"]]
        if scen == "concurrent_duplicate": ids.append(post(f"{run_id}:{case_id}-dup")["id"])
        states = []; t0 = time.time(); j = {}
        for eid in ids:
            while time.time() - t0 < 200:
                j = c.get(f"{h.API}/v1/executions/{eid}").json()
                if j.get("state") in h.TERMINAL: break
                time.sleep(0.5)
            states.append((j.get("state"), j.get("error_category")))
        runs.append({"scenario": scen, "customer_id": cid, "variant_case": cs["id"], "case_id": case_id, "states": states, "claim_count": j.get("claim_count")})
        ev.append({"case_id": case_id, "category": "adaptive_faults", "scenario": "register_variant", "customer_id": cid, "expected": G.exp("created", "equals_portal", True, ["SUCCEEDED"])})
        print(scen, cid, states, flush=True)
httpx.delete(f"{h.PORTAL_ADMIN}/admin/variant", headers=h.ADM, timeout=20)
scores = rb.evaluate(run_id, ev); byc = {s["case_id"]: s for s in scores if "_global" not in s}
rows = [{**r, "score": byc.get(r["case_id"])} for r in runs]
rb.write_jsonl(out / "rows.jsonl", rows)
summ = {}
for scen, _ in plan:
    rs = [r for r in rows if r["scenario"] == scen]
    summ[scen] = {"cases": len(rs), "verified_true_success": sum(r["score"]["classification"] == "true_success" for r in rs), "classifications": sorted({r["score"]["classification"] for r in rs}),
                  "duplicate_records": sum(r["score"]["duplicate_records"] for r in rs), "wrong_control_activations": sum(len(r["score"]["wrong_control_events"]) for r in rs), "false_success": sum(r["score"]["classification"] == "false_success" for r in rs),
                  "final_states": [r["states"] for r in rs]}
(out / "summary.json").write_text(json.dumps(summ, indent=1)); print(json.dumps({k: {x: y for x, y in v.items() if x != "final_states"} for k, v in summ.items()}, indent=1))
rb.set_worker({})
