"""Phase 2B full-stack adaptive benchmark: public API -> PostgreSQL coordinator -> durable worker lease -> containerised browser worker (recovery on/off) -> real portal (changed interface
served by the sandbox portal itself) -> CRM sync -> independent evaluator container (read-only DB view). One run = one condition (worker recovery configuration).
Usage: python run_fullstack.py --tag NAME --condition T1|DET|FORM|HYB --spec-mode legacy|rich|connector --cases FILE_OR_dev:N --out-dir artifacts/phase2b/fullstack/NAME"""
import argparse, json, os, pathlib, subprocess, sys, time
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "benchmarks"), str(ROOT / "benchmarks/phase1"), str(ROOT / "benchmarks/phase2"), str(ROOT / "benchmarks/phase2b"), str(ROOT / "src")]
import httpx
import guard

COND = {"T1": dict(PILOT_RECOVERY="off", PILOT_FORM_RECOVERY="0"), "DET": dict(PILOT_RECOVERY="deterministic", PILOT_FORM_RECOVERY="0"), "FORM": dict(PILOT_RECOVERY="deterministic", PILOT_FORM_RECOVERY="1"),
        "HYB": dict(PILOT_RECOVERY="hybrid", PILOT_FORM_RECOVERY="1", PILOT_INFERENCE_URL="http://inference_gateway:8080"), "DOWN_HYB": dict(PILOT_RECOVERY="hybrid", PILOT_FORM_RECOVERY="0", PILOT_INFERENCE_URL="http://inference_gateway:8080"),        # gateway stopped by the operator: fallback demonstration
        "HYB_NOFORM": dict(PILOT_RECOVERY="hybrid", PILOT_FORM_RECOVERY="0", PILOT_INFERENCE_URL="http://inference_gateway:8080")}


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--tag", required=True); ap.add_argument("--condition", required=True, choices=list(COND)); ap.add_argument("--spec-mode", default="legacy")
    ap.add_argument("--cases", default="dev:100"); ap.add_argument("--out-dir", required=True); ap.add_argument("--timeout", type=int, default=150); a = ap.parse_args()
    out = pathlib.Path(a.out_dir)
    if out.exists() and any(out.iterdir()): raise SystemExit(f"REFUSED: {out} exists and is not empty")
    out.mkdir(parents=True, exist_ok=True); guard.check(out / "rows.jsonl")
    os.environ["PILOT_ARTIFACT_DIR"] = str(out)
    import harness as h, run_benchmarks as rb, generate as G
    from adaptive_workflow import workflow_id
    if a.cases.startswith("file:"): cases = json.loads(pathlib.Path(a.cases[5:]).read_text())
    else:
        from corpus import e2e_cases
        sp, n = a.cases.split(":"); cases = e2e_cases(sp, int(n))
    # --- worker configuration for this condition (recreate the worker only; nothing else is touched)
    env = {**os.environ, **COND[a.condition]}
    if a.condition.startswith("HYB"): subprocess.run(h.COMPOSE + ["--profile", "inference", "up", "-d", "inference_gateway"], env=env, capture_output=True)
    r = subprocess.run(h.COMPOSE + ["up", "-d", "--force-recreate", "--no-deps", "worker"], env=env, capture_output=True, text=True); time.sleep(8)
    h.reset({})
    ev_cases, runs = [], []
    run_id = f"fs{a.tag[:8]}{int(time.time()) % 100000}"
    with httpx.Client(headers={"Authorization": f"Bearer {h.KEY['ta']}"}, timeout=30) as c:
        for i, cs in enumerate(cases):
            cid = f"SRC-{i + 1:04d}"; case_id = f"{run_id}-{cs['id']}"; supported = bool(cs["expect"].get("record"))
            httpx.post(f"{h.PORTAL_ADMIN}/admin/variant", json={"case_id": case_id, "variant": cs["variant"]}, headers=h.ADM, timeout=20).raise_for_status()
            t0 = time.time(); r = c.post(f"{h.API}/v1/executions", json={"workflow_id": workflow_id(a.spec_mode), "input": {"customer_id": cid}, "idempotency_key": f"{run_id}:{case_id}"})
            if r.status_code != 202: runs.append({"case": cs["id"], "state": f"API_{r.status_code}"}); continue
            eid = r.json()["id"]; j = {}
            while time.time() - t0 < a.timeout:
                j = c.get(f"{h.API}/v1/executions/{eid}").json()
                if j.get("state") in h.TERMINAL: break
                time.sleep(0.4)
            runs.append({"case": cs["id"], "case_id": case_id, "category": cs["category"], "customer_id": cid, "supported": supported, "state": j.get("state"), "error_category": j.get("error_category"), "observed_s": round(time.time() - t0, 2), "execution_id": eid, "detail": json.dumps(j)[:3000]})
            ev_cases.append({"case_id": case_id, "category": cs["category"], "scenario": "register_variant", "customer_id": cid,
                             "expected": G.exp("created" if supported else "absent", "equals_portal" if supported else "none", supported, ["SUCCEEDED"] if supported else ["FAILED"])})
            if i % 10 == 0: print(i, j.get("state"), flush=True)
    httpx.delete(f"{h.PORTAL_ADMIN}/admin/variant", headers=h.ADM, timeout=20)
    scores = rb.evaluate(run_id, ev_cases); byc = {s.get("case_id"): s for s in scores if "_global" not in s}
    rows = [{**r, "score": byc.get(r.get("case_id")), "condition": a.condition, "spec_mode": a.spec_mode} for r in runs]
    rb.write_jsonl(out / "rows.jsonl", rows); (out / "global.json").write_text(json.dumps([s for s in scores if "_global" in s], indent=1))
    gl = subprocess.run(["docker", "logs", "pilot_p1-inference_gateway-1"], capture_output=True, text=True).stdout if a.condition.startswith("HYB") else ""
    (out / "meta.json").write_text(json.dumps({"tag": a.tag, "condition": a.condition, "spec_mode": a.spec_mode, "env": COND[a.condition], "run_id": run_id, "n": len(cases), "gateway_log_lines": gl.count('"status": 200') if gl else 0}, indent=1))
    ok = sum(1 for r in rows if r["score"] and r["score"]["classification"] == "true_success"); print("true_success", ok, "/", sum(r["supported"] for r in rows))

main()
