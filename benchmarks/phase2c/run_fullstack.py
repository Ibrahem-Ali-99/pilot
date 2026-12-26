"""Phase 2C full-stack benchmark: public API -> PostgreSQL coordinator -> worker lease -> containerised browser worker -> variant portal -> CRM -> independent evaluator.
Every run is a new immutable directory under artifacts/phase2c/. Rows are persisted per case; `--resume DIR` continues an interrupted run without repeating cases.

  python benchmarks/phase2c/run_fullstack.py --name modeA --cases benchmarks/phase2b/cohorts/newcal.json [--mappings 1] [--offset 136] [--limit N] [--resume DIR]"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / p) for p in ("benchmarks", "benchmarks/phase1", "benchmarks/phase2", "benchmarks/phase2b", "src")]
import httpx

import artifacts
import resource_supervisor as rs

COND = {"T1": dict(PILOT_RECOVERY="off", PILOT_FORM_RECOVERY="0"), "DET": dict(PILOT_RECOVERY="deterministic", PILOT_FORM_RECOVERY="0"),
        "FORM": dict(PILOT_RECOVERY="deterministic", PILOT_FORM_RECOVERY="1")}


def pending(cases: list[dict], rows: list[dict]) -> list[tuple[int, dict]]:
    done = {r["case"] for r in rows}
    return [(i, c) for i, c in enumerate(cases) if c["id"] not in done]


def submission_key(run_id: str, case_id: str) -> str:
    return f"{run_id}:{case_id}"                              # the evaluator looks executions up by this exact key


def start_worker(h, condition: str, mappings: int) -> dict:
    cfg = {**COND[condition], "PILOT_MAPPINGS": str(mappings)}
    r = subprocess.run(h.COMPOSE + ["up", "-d", "--force-recreate", "--no-deps", "worker"], env={**os.environ, **cfg}, capture_output=True, text=True)
    if r.returncode: raise SystemExit("worker start failed: " + r.stderr[-400:])
    time.sleep(8)
    return cfg


def run_case(h, G, client, run_id: str, workflow: str, i: int, cs: dict, offset: int, timeout: int) -> tuple[dict, dict]:
    cid = f"SRC-{offset + i + 1:04d}"; case_id = f"{run_id}-{cs['id']}"; supported = bool(cs["expect"].get("record"))
    httpx.post(f"{h.PORTAL_ADMIN}/admin/variant", json={"case_id": case_id, "variant": cs["variant"]}, headers=h.ADM, timeout=20).raise_for_status()
    t0 = time.time()
    r = client.post(f"{h.API}/v1/executions", json={"workflow_id": workflow, "input": {"customer_id": cid}, "idempotency_key": submission_key(run_id, case_id)})
    row = {"case": cs["id"], "case_id": case_id, "category": cs["category"], "customer_id": cid, "supported": supported}
    ev = {"case_id": case_id, "category": cs["category"], "scenario": "register_variant", "customer_id": cid,
          "expected": G.exp("created" if supported else "absent", "equals_portal" if supported else "none", supported, ["SUCCEEDED"] if supported else ["FAILED"])}
    if r.status_code != 202: return {**row, "state": f"API_{r.status_code}"}, ev
    eid = r.json()["id"]; j = {}
    while time.time() - t0 < timeout:
        j = client.get(f"{h.API}/v1/executions/{eid}").json()
        if j.get("state") in h.TERMINAL: break
        time.sleep(0.4)
    row.update(state=j.get("state"), error_category=j.get("error_category"), error_message=j.get("error_message"), execution_id=eid, observed_s=round(time.time() - t0, 2))
    if j.get("state") != "SUCCEEDED":
        row["evidence"] = [e["summary"] for e in client.get(f"{h.API}/v1/executions/{eid}/evidence").json() if e["kind"] == "error"][-2:]
    return row, ev


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True); ap.add_argument("--cases", required=True); ap.add_argument("--condition", default="FORM", choices=list(COND))
    ap.add_argument("--spec-mode", default="connector"); ap.add_argument("--mappings", type=int, default=0); ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--tenant", default="ta", choices=["ta", "tb"]); ap.add_argument("--limit", type=int, default=0); ap.add_argument("--resume", default=""); ap.add_argument("--timeout", type=int, default=150)
    a = ap.parse_args()
    cases = json.loads(pathlib.Path(a.cases).read_text())
    meta = {k: getattr(a, k) for k in ("cases", "condition", "spec_mode", "mappings", "offset", "tenant")}
    meta["cases_sha256"] = __import__("hashlib").sha256(pathlib.Path(a.cases).read_bytes()).hexdigest()
    if a.resume:
        run = artifacts.Run.open(a.resume, "phase2c")
        if run.meta["meta"] != meta: raise SystemExit(f"resume parameters differ from the run: {run.meta['meta']}")
    else:
        run = artifacts.Run.create("phase2c", a.name, meta=meta)
    print("run", run.dir)
    os.environ["PILOT_ARTIFACT_DIR"] = str(run.dir)
    import generate as G, harness as h, run_benchmarks as rb
    from adaptive_workflow import workflow_id
    sup = rs.Supervisor(on_breach=rs.stop_pilot_worker)
    todo = pending(cases, run.rows("rows.jsonl"))
    if a.limit: todo = todo[: a.limit]
    sup.admit(start=True)
    cfg = start_worker(h, a.condition, a.mappings)
    if not a.resume: h.reset({})                       # a resumed run keeps the sandbox state written by its completed cases
    try:
        with sup, httpx.Client(headers={"Authorization": f"Bearer {h.KEY[a.tenant]}"}, timeout=30) as client:
            for n, (i, cs) in enumerate(todo):
                sup.admit()
                row, ev = run_case(h, G, client, run.run_id, workflow_id(a.spec_mode), i, cs, a.offset, a.timeout)
                if sup.breached: raise rs.ResourceBlocked("free RAM crossed the floor during a case; its row is not recorded")
                run.append_row("rows.jsonl", {**row, "eval_case": ev})
                if n % 20 == 0: print(n, row["case"], row["state"], f"free={sup.reader():.1f}GB", flush=True)
    finally:                                                  # keep the supervisor evidence even when the workload is stopped
        run.write_json(f"resources_{time.time_ns()}.json", {**sup.report(), "worker_env": cfg})
    httpx.delete(f"{h.PORTAL_ADMIN}/admin/variant", headers=h.ADM, timeout=20)
    rows = run.rows("rows.jsonl")
    if len(rows) < len(cases): print(f"INCOMPLETE {len(rows)}/{len(cases)}: resume with --resume {run.dir}"); return
    scores = rb.evaluate(run.run_id, [r["eval_case"] for r in rows], tenant=a.tenant)
    by = {s["case_id"]: s for s in scores if "_global" not in s}
    missing = [k for k, s in by.items() if s["execution_state"] == "MISSING"]
    if missing: raise SystemExit(f"evaluator found no execution for {len(missing)} cases (first {missing[0]}); run left unfinalized")
    scored = [{**{k: v for k, v in r.items() if k != "eval_case"}, "score": by.get(r["case_id"])} for r in rows]
    run.write_text("scored_rows.jsonl", "".join(json.dumps(r, default=str) + "\n" for r in scored))
    sys.path.insert(0, str(ROOT / "benchmarks/phase2c"))
    from summarize import summarize
    s = summarize(scored, [g for g in scores if "_global" in g])
    run.write_json("summary.json", s); run.finalize({"true_success": s["true_success"], "resolvable": s["resolvable"]})
    print(json.dumps({k: v for k, v in s.items() if k != "by_category"}))


if __name__ == "__main__":
    main()
