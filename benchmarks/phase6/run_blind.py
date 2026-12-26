"""Runs a frozen blind case file once against the running stack and records what the applications and PILOT persisted.
public API -> PostgreSQL -> containerised worker -> sandbox applications, tenant `ta`, at most --window cases in flight.
EVERY approval decision is SIMULATED by this script through the real authorization API; no person decided anything.
usage: run_blind.py CASES_JSON [--name NAME] [--window 4]"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import subprocess
import sys
import time

import httpx

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / p) for p in ("benchmarks/phase6", "benchmarks", "benchmarks/phase5", "benchmarks/phase4", "sandbox/common", "scripts", "src")]
import artifacts as A  # noqa: E402
import pilot_deploy as D  # noqa: E402
import resource_supervisor as rs  # noqa: E402
import run_supplier as P5  # noqa: E402
import run_guard as G  # noqa: E402
import score_blind as S  # noqa: E402
from run_oversight import psql  # noqa: E402

WRITE_STEP = {"register": "register", "update_crm": "update_crm", "update_oms": "update_oms", "ack_warehouse": "ack_warehouse", "create_profile": "create_profile",
              "save_contact": "save_contact", "upload_documents": "upload_documents", "finalize": "finalize", "set_registration": "set_registration"}
BROWSER_WRITES = {"register", "ack_warehouse", "create_profile", "save_contact", "upload_documents", "finalize"}
CHANGE = {"supplier_phone": "change_phone", "document_new_version": "new_document_version", "portal_extra_document": "portal_document"}
CASE_LIMIT_S = 900


def kill_point(case: dict) -> str:
    step, when = WRITE_STEP[case["kill_worker"]["write"]], case["kill_worker"]["when"]
    if when == "before": return f"before:{step}"
    return f"after_click:{step}" if step in BROWSER_WRITES else f"after_step:{step}"


def admin(path: str, body: dict) -> None:
    httpx.post(f"{D.url('crm')}/admin/{path}", json=body, headers=P5.ADM, timeout=600).raise_for_status()


def export() -> dict:
    r = httpx.get(f"{D.url('crm')}/admin/demo/export", params={"prefix": "3"}, headers=P5.ADM, timeout=600)
    r.raise_for_status()
    return r.json()


def load(cases: list[dict]) -> None:
    body: dict = {"prefix": "3", "customers": [], "portal_customers": [], "orders": [], "shipments": []}
    suppliers, profiles, faults = [], [], []
    for c in cases:
        rec, sid = c["records"], S.identifier(c)
        if c["workflow"] == "register_customer":
            if rec.get("crm"): body["customers"].append(rec["crm"])
            body["portal_customers"] += rec.get("portal_existing", [])
        elif c["workflow"] == "sync_fulfillment":
            if rec.get("oms"): body["orders"].append(rec["oms"])
            body["shipments"] += rec.get("shipments", [])
        else:
            if rec.get("procurement"): suppliers.append({"supplier": {**rec["procurement"], "tenant": "ta"}, "docs": rec.get("documents", [])})
            if p := rec.get("portal_existing"):
                profiles.append({"owner": sid, "supplier_ref": sid, "fields": p, "status": p["status"], "contact": bool(p.get("contact_name")), "docs": p.get("documents", [])})
        faults += [{"target": f["target"], "key": f["key"], "fault": f["fault"], "remaining": f.get("times", 1)} for f in c.get("faults") or []]
    admin("demo/load", body)
    admin("suppliers/purge", {"demo": True, "prefix": "3"})
    # the portal records of this synthetic range are gone, so PILOT's claims on their tax identities are released with them
    subprocess.run(["docker", "exec", "pilot_p1-postgres-1", "psql", "-U", "postgres", "-d", "pilot", "-v", "ON_ERROR_STOP=1", "-c",
                    "delete from identity_claims where business_key like 'SUP-3%'"], check=True, capture_output=True)
    admin("suppliers/load", {"suppliers": suppliers, "profiles": profiles, "faults": faults})


class Runner:
    def __init__(self, run: A.Run, window: int):
        self.run, self.window = run, window
        self.oper, self.appr, self.admin = (P5.Human(n) for n in ("oper", "appr", "admin"))
        self.executions: dict[str, list[dict]] = {}
        self.timeouts = G.Timeouts()

    def policy(self, enabled: bool) -> None:
        P5.Bench.policy(self, enabled)

    def release_holders(self) -> int:
        """Unfinished executions of earlier runs hold their record; cancel them (their history stays)."""
        n = 0
        for state in ("PENDING", "RETRY_WAIT", "AWAITING_APPROVAL", "RECONCILIATION_REQUIRED", "RUNNING"):
            for e in self.oper.get("/v1/executions", params={"state": state, "limit": 500}).json():
                self.oper.post(f"/v1/executions/{e['id']}/cancel").raise_for_status(); n += 1
        return n

    def submit(self, case: dict) -> list[dict]:
        key = {S.ID_FIELD[case["workflow"]]: S.identifier(case)}
        out = []
        for n in range(case.get("submissions", 1)):
            r = self.oper.post("/v1/executions", {"workflow_id": case["workflow"], "input": key, "idempotency_key": G.submission_key(self.run.run_id, case["id"], n)})
            out.append({"execution_id": r.json()["id"], "state": "PENDING"} if r.status_code < 300 else
                       {"execution_id": None, "state": f"REJECTED_{r.status_code}", "error_message": r.text[:300]})
        return out

    def pending_approvals(self) -> dict[str, str]:
        r = self.appr.get("/v1/approvals", params={"status": "PENDING", "limit": 500})
        r.raise_for_status()                                   # an error answer must stop the run, never read as "nothing pending"
        items = r.json()
        return {a["execution_id"]: a["id"] for a in items}

    def refresh(self, runs: list[dict]) -> None:
        for r in runs:
            if not r["execution_id"] or r["state"] in P5.TERMINAL: continue
            e = self.oper.get(f"/v1/executions/{r['execution_id']}").json()
            r.update(state=e["state"], error_category=e["error_category"], error_message=e["error_message"], result=(e["output"] or {}).get("result"),
                     waiting_on=e.get("waiting_on"))

    def drive(self, cases: list[dict]) -> None:
        queue, flight = list(cases), {}
        total = len(cases)
        while queue or flight:
            while queue and len(flight) < self.window:
                self.sup.admit()
                case = queue.pop(0)
                flight[case["id"]] = {"case": case, "runs": self.submit(case), "since": time.time(), "changed": False}
                self.executions[case["id"]] = flight[case["id"]]["runs"]
            waiting = None
            for cid, f in list(flight.items()):
                case, runs = f["case"], f["runs"]
                self.refresh(runs)
                for r in runs:
                    if r["state"] != "AWAITING_APPROVAL" or case.get("decision") == "none": continue
                    waiting = self.pending_approvals() if waiting is None else waiting
                    aid = waiting.get(r["execution_id"])
                    if not aid: continue
                    if case.get("change_after_request") and not f["changed"]:
                        admin("suppliers/mutate", {"supplier_id": S.identifier(case), "kind": CHANGE[case["change_after_request"]]}); f["changed"] = True
                    verb = "reject" if case.get("decision") == "reject" else "approve"
                    code = self.appr.post(f"/v1/approvals/{aid}/{verb}", {"reason": "SIMULATED"}).status_code
                    r.setdefault("decision_codes", []).append([verb, code])
                finished = all(r["state"] in P5.TERMINAL or r["state"].startswith("REJECTED") for r in runs)
                parked = case.get("decision") == "none" and all(r["state"] == "AWAITING_APPROVAL" or r.get("waiting_on") or r["state"] in P5.TERMINAL for r in runs) \
                    and any(r["state"] == "AWAITING_APPROVAL" for r in runs)
                timed_out = not (finished or parked) and time.time() - f["since"] > CASE_LIMIT_S
                if finished or parked or timed_out:
                    if timed_out:
                        runs[0]["harness"] = "timed out"; print(f"  TIMEOUT {cid} after {CASE_LIMIT_S} s", flush=True)
                    del flight[cid]
                    self.timeouts.note(timed_out)
                    seen = self.timeouts.completed + self.timeouts.timed_out
                    if seen % 50 == 0 or not (queue or flight):
                        print(f"  {self.timeouts.completed} completed, {self.timeouts.timed_out} timed out (this pool: {total} cases)", flush=True)
            if any(f["case"].get("kill_worker") for f in flight.values()): revive_worker()
            rs.pause(0.5)


def revive_worker() -> None:
    """A killed worker sits out Docker's restart delay (up to a minute each time). Only an exited one is restarted; a running one never is."""
    state = subprocess.run(["docker", "inspect", "-f", "{{.State.Status}}", "pilot_p1-worker-1"], capture_output=True, text=True).stdout.strip()
    if state == "restarting": subprocess.run(["docker", "restart", "-t", "0", "pilot_p1-worker-1"], capture_output=True)


def main() -> None:
    ap = argparse.ArgumentParser(); ap.add_argument("cases", type=pathlib.Path); ap.add_argument("--name", default="blind"); ap.add_argument("--window", type=int, default=4)
    ap.add_argument("--smoke", action="store_true", help="10 cases covering every pool; only ever for cases already seen")
    a = ap.parse_args()
    raw = a.cases.read_bytes()
    cases = json.loads(raw)["cases"]
    if a.smoke: cases, a.name = G.smoke_cases(cases), a.name + "-smoke"
    sup = rs.Supervisor(on_breach=rs.stop_pilot_worker); sup.admit(start=True)
    run = A.Run.create("phase6", a.name, meta={"cases": len(cases), "cases_sha256": hashlib.sha256(raw).hexdigest(), "window": a.window, "decisions": "SIMULATED",
                                               "evidence": "blind-authored by a separate AI context; NOT an independent evaluation"})
    run.write_bytes("cases.json", raw)
    bench = Runner(run, a.window)
    bench.sup = sup
    print("released", bench.release_holders(), "unfinished executions of earlier runs", flush=True)
    started, invalid = time.time(), ""
    try:
        with rs.guarded(sup, run):
            bench.policy(False)
            P5.worker()
            load(cases)
            run.write_json("state_before.json", export())
            pools = {}
            for c in cases:
                pools.setdefault((c.get("mode") == "approval", bool(c.get("kill_worker"))), []).append(c)
            for (approval, killing), pool in sorted(pools.items()):
                bench.policy(approval)
                P5.worker({S.identifier(c): kill_point(c) for c in pool} if killing else None)
                rs.pause(5)
                t0 = time.time()
                print(f"pool approval={approval} kill={killing}: {len(pool)} cases", flush=True)
                bench.drive(pool)
                run.append_row("pools.jsonl", {"pool": f"approval={approval},kill={killing}", "cases": len(pool), "seconds": round(time.time() - t0, 1)}, key="pool")
            for runs in bench.executions.values(): bench.refresh(runs)
            run.write_json("state_after.json", export())
    except G.RunInvalid as e:
        invalid = str(e)
    finally:
        if not sup.breached: P5.worker()
        bench.policy(False)
        run.write_json("executions.json", bench.executions)
        ids = [r["execution_id"] for v in bench.executions.values() for r in v if r["execution_id"]]
        rows = psql("select coalesce(json_agg(json_build_object('execution_id', execution_id, 'status', status, 'step_id', step_id, 'decided_by', decided_by_name)), '[]') "
                    f"from approvals where execution_id = any('{{{','.join(ids)}}}'::uuid[])") if ids else "[]"
        run.write_json("approvals.json", json.loads(rows))
        summary = {"seconds": round(time.time() - started, 1), "resources": sup.report(), "completed": bench.timeouts.completed, "timed_out": bench.timeouts.timed_out, "invalid": invalid}
        if (run.dir / "state_after.json").exists():
            scored, totals = S.score_run(run.dir, cases)
            run.write_json("rows.json", scored); summary.update(totals)
        run.write_json("summary.json", summary)
        run.finalize()
        bench.release_holders()
        print("run", run.dir)
        print(json.dumps({k: summary.get(k) for k in ("completed", "timed_out", "invalid", "cases_scored", "all", "normal", "adversarial", "safety", "stray_writes")}, indent=1)[:6000])
    if invalid: raise SystemExit(f"INVALID RUN: {invalid}")


if __name__ == "__main__":
    main()
