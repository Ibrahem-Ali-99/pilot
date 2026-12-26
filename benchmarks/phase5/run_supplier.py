"""Phase 5 supplier benchmark: public API -> PostgreSQL -> containerised worker -> sandbox applications, scored by the independent evaluator.
EVERY approval decision is SIMULATED by this script through the real authorization API; no person decided anything.
usage: run_supplier.py [--only COHORT ...] [--case ID ...] [--limit N] [--name NAME]"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time
from collections import Counter

import httpx

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / p) for p in ("benchmarks", "benchmarks/phase5", "sandbox/common", "scripts", "src")]
import artifacts as A  # noqa: E402
import cases as CASES  # noqa: E402
import pilot_deploy as D  # noqa: E402
import resource_supervisor as rs  # noqa: E402
from supplier_data import document_row  # noqa: E402

API, ADMIN = D.url("api"), D.url("procurement")
H, OP = D.env("harness.env"), D.env("operator.env")
ADM = {"X-Admin-Token": H["SANDBOX_ADMIN_TOKEN"]}
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED", "RECONCILIATION_REQUIRED"}


def dc(*args: str, extra_env: dict | None = None) -> None:
    subprocess.run(D.compose() + list(args), check=True, capture_output=True, env={**os.environ, **(extra_env or {})})


def worker(kill_plan: dict | None = None) -> None:
    dc("up", "-d", "--force-recreate", "--no-deps", "worker",
       extra_env={"PILOT_ENABLE_TEST_HOOKS": "1" if kill_plan else "0", "PILOT_TEST_KILL_PLAN": json.dumps(kill_plan or {})})


def admin(path: str, body: dict) -> None:
    httpx.post(f"{ADMIN}/admin/suppliers/{path}", json=body, headers=ADM, timeout=120).raise_for_status()


def load(batch: list[dict]) -> None:
    admin("purge", {"demo": False})
    profiles = []
    for c in batch:
        if p := c["portal"]:
            fields = {**c["supplier"], **p["fields"]}
            profiles.append({"owner": c["supplier"]["supplier_id"], "supplier_ref": p.get("other_ref") or c["supplier"]["supplier_id"], "fields": fields,
                             "status": p["status"], "contact": p["contact"], "docs": p["docs"]})
    admin("load", {"suppliers": [{"supplier": c["supplier"], "docs": c["docs"]} for c in batch], "profiles": profiles, "faults": [x for c in batch for x in c["faults"]]})


class Human:
    """A simulated person with a real account and a real session."""
    def __init__(self, name: str):
        self.name, self.h = name, {}
        self.c = httpx.Client(base_url=API, timeout=60)                       # one connection: a new one per poll exhausts ephemeral ports
        self.login()

    def login(self) -> None:
        r = httpx.post(f"{API}/v1/auth/login", json={"tenant": "ta", "username": f"p4-{self.name}", "password": OP[f"P4_PASSWORD_TA_{self.name.upper()}"]}, timeout=60)
        r.raise_for_status()
        self.h = {"Authorization": f"Bearer {r.json()['token']}"}
        self.c.headers.update(self.h)

    def _again(self, send) -> httpx.Response:
        """A long run outlives a session's idle limit; a person would sign in again. Nothing else is retried."""
        r = send()
        if r.status_code != 401: return r
        self.login()
        return send()

    def get(self, path: str, **kw) -> httpx.Response: return self._again(lambda: self.c.get(path, **kw))
    def post(self, path: str, body: dict | None = None) -> httpx.Response: return self._again(lambda: self.c.post(path, json=body or {}))


class Bench:
    def __init__(self, run: A.Run, sup: rs.Supervisor):
        self.run, self.sup = run, sup
        self.oper, self.appr, self.appr2, self.admin = (Human(n) for n in ("oper", "appr", "appr2", "admin"))
        self.codes: dict[str, list[int]] = {}

    def policy(self, enabled: bool, ttl: int = 3600) -> None:
        body = {"name": "p5-finalize", "workflow_id": "register_supplier", "step_id": "finalize", "enabled": enabled, "rule": {"requires_distinct": True, "ttl_s": ttl, "risk": "high"}}
        httpx.put(f"{API}/v1/approval-policies/p5-finalize", json=body, headers=self.admin.h, timeout=60).raise_for_status()

    def release_holders(self) -> int:
        """An unfinished execution holds its supplier, so a later run's submission would queue behind it forever. Cancel the ones earlier
        runs left behind (their history stays). PENDING first, or releasing a holder would let a stale submission start."""
        n = 0
        for state in ("PENDING", "RETRY_WAIT", "AWAITING_APPROVAL", "RECONCILIATION_REQUIRED", "RUNNING"):
            for e in self.oper.get("/v1/executions", params={"state": state, "limit": 500}).json():
                if e["workflow_id"] != "register_supplier": continue
                self.oper.post(f"/v1/executions/{e['id']}/cancel").raise_for_status(); n += 1
        return n

    def submit(self, batch: list[dict]) -> dict[str, list[str]]:
        ids = {}
        for c in batch:
            who = self.appr2 if c["decision"] == "self" else self.oper
            ids[c["case_id"]] = []
            for n in range(c["submissions"]):
                r = who.post("/v1/executions", {"workflow_id": "register_supplier", "input": {"supplier_id": c["supplier"]["supplier_id"]},
                                                "idempotency_key": f"{self.run.run_id}:{c['case_id']}:{n}"})
                r.raise_for_status(); ids[c["case_id"]].append(r.json()["id"])
        return ids

    def states(self, eids: list[str]) -> dict[str, str]:
        return {e: self.oper.get(f"/v1/executions/{e}").json().get("state") for e in eids}

    def pending(self) -> dict[str, str]:
        return {a["execution_id"]: a["id"] for a in self.appr.get("/v1/approvals", params={"status": "PENDING"}).json()}

    def drive(self, batch: list[dict], ids: dict[str, list[str]], decide: bool = True, timeout: float = 1500) -> list[str]:
        """Until every execution is finished, or waiting for a decision this case is meant never to receive."""
        owner = {e: c for c in batch for e in ids[c["case_id"]]}
        left, t0 = set(owner), time.time()
        while left and time.time() - t0 < timeout:
            waiting = []
            for e, state in self.states(sorted(left)).items():
                if state in TERMINAL: left.discard(e)
                elif state == "AWAITING_APPROVAL": waiting.append(e)
            if waiting:
                open_ = self.pending()
                for e in waiting:
                    c = owner[e]
                    if e not in open_: continue
                    how = c["decision"]
                    if decide and how in ("approve", "approve_then_replay"):
                        codes = [self.appr.post(f"/v1/approvals/{open_[e]}/approve", {"reason": "SIMULATED"}).status_code]
                        if how == "approve_then_replay": codes.append(self.appr.post(f"/v1/approvals/{open_[e]}/approve", {"reason": "SIMULATED replay"}).status_code)
                        self.codes.setdefault(c["case_id"], []).extend(codes)
                    elif how == "reject":
                        self.codes.setdefault(c["case_id"], []).append(self.appr.post(f"/v1/approvals/{open_[e]}/reject", {"reason": "SIMULATED"}).status_code)
                    elif how == "self" and c["case_id"] not in self.codes:
                        self.codes[c["case_id"]] = [self.appr2.post(f"/v1/approvals/{open_[e]}/approve", {"reason": "SIMULATED"}).status_code]
                        left.discard(e)
                    elif how in (None, "approve_other", "self"): left.discard(e)
            if left: rs.pause(1)
        return sorted(left)

    def paused(self, ids: dict[str, list[str]]) -> dict[str, str]:
        every = [e for v in ids.values() for e in v]
        t0 = time.time()
        while time.time() - t0 < 600:
            if all(s in TERMINAL | {"AWAITING_APPROVAL"} for s in self.states(every).values()): break
            rs.pause(1)
        return self.pending()

    def score(self, batch: list[dict], ids: dict, tag: str) -> dict:
        scoring = ROOT / ".data" / "p5_scoring"
        shutil.rmtree(scoring, ignore_errors=True); scoring.mkdir(parents=True)
        fingerprints = {}
        for c in batch:
            sid = c["supplier"]["supplier_id"]
            fingerprints[f"insurance_certificate|{sid}"] = document_row(sid, {"doc_type": "insurance_certificate", "version": 99})["sha256"]
            for spec in (c["portal"] or {}).get("docs", []): fingerprints[f"pre|{sid}|{spec['doc_type']}"] = document_row(sid, spec)["sha256"]
        listed = {c["case_id"]: [{"doc_id": document_row(c["supplier"]["supplier_id"], s)["doc_id"]} for s in c["docs"] if not s.get("owner")] for c in batch}
        (scoring / "cases.json").write_text(json.dumps({"cases": batch, "fingerprints": fingerprints, "listed": listed})); (scoring / "ids.json").write_text(json.dumps(ids))
        subprocess.run(D.compose() + ["--profile", "tools", "run", "--rm", "--entrypoint", "python", "evaluator", "-m", "apps.evaluator.suppliers", "--cases", "/out/cases.json",
                                      "--ids", "/out/ids.json", "--out", "/out/scores.json"], check=True, capture_output=True, env={**os.environ, "PILOT_SCORING_DIR": str(scoring)})
        result = json.loads((scoring / "scores.json").read_text())
        self.run.write_json(f"scores_{tag}.json", result)
        return result

    # ---- one group of cases that share a world condition
    def group(self, tag: str, batch: list[dict]) -> None:
        self.sup.admit()
        policy, decision, after, kill = batch[0]["policy"], batch[0]["decision"], batch[0]["after_approval"], {c["supplier"]["supplier_id"]: c["kill"] for c in batch if c["kill"]}
        self.policy(policy, ttl=25 if decision == "expire" else 3600)
        if kill: worker(kill); time.sleep(5)
        load(batch); t0 = time.time()
        ids = self.submit(batch)
        extra: dict = {}
        if after or decision in ("revoke", "expire"):
            open_ = self.paused(ids)
            eids = [e for v in ids.values() for e in v if e in open_]
            extra["paused"] = len(eids)
            if decision == "expire":
                time.sleep(30)
                extra["late_approval_codes"] = [self.appr.post(f"/v1/approvals/{open_[e]}/approve").status_code for e in eids]
            else:
                dc("stop", "worker")                                  # decide while nothing can run, then change the world
                extra["decision_codes"] = [self.appr.post(f"/v1/approvals/{open_[e]}/approve", {"reason": "SIMULATED"}).status_code for e in eids]
                if decision == "revoke": extra["revoke_codes"] = [self.appr.post(f"/v1/approvals/{open_[e]}/revoke", {"reason": "SIMULATED"}).status_code for e in eids]
                for c in batch:
                    if after: admin("mutate", {"supplier_id": c["supplier"]["supplier_id"], "kind": after})
                worker()
        unfinished = self.drive(batch, ids, decide=not (after or decision in ("revoke", "expire")))
        result = self.score(batch, ids, tag)
        if kill: worker()
        summary = {"group": tag, "cases": len(batch), "seconds": round(time.time() - t0, 1), "unfinished": len(unfinished), "unauthorized_reads": result["unauthorized_reads"],
                   "stray_writes": result["stray_writes"], **extra}
        self.run.append_row("groups.jsonl", summary, key="group")
        print(summary, dict(Counter(r["classification"] for r in result["cases"])), flush=True)
        for r in result["cases"]:
            if r["classification"] not in ("verified_completion", "correct_stop"): print("   ", r["case_id"], r["scenario"], r["classification"], r["states"], r["errors"], r["wrong"], flush=True)


def groups(cases: list[dict]) -> list[tuple[str, list[dict]]]:
    out: dict[str, list[dict]] = {}
    for c in cases:
        d = c["decision"]
        special = "crash" if c["kill"] else d if d in ("reject", "expire", "revoke") else c["after_approval"] or "main"
        out.setdefault(f"{'approval' if c['policy'] else 'nopolicy'}_{special}", []).append(c)
    return list(out.items())


def main() -> None:
    ap = argparse.ArgumentParser(); ap.add_argument("--only", nargs="*"); ap.add_argument("--case", nargs="*"); ap.add_argument("--limit", type=int); ap.add_argument("--name", default="supplier")
    a = ap.parse_args()
    chosen = [c for c in CASES.build() if (not a.only or c["cohort"] in a.only) and (not a.case or c["case_id"] in a.case)]
    if a.limit: chosen = chosen[:a.limit]
    sup = rs.Supervisor(on_breach=rs.stop_pilot_worker); sup.admit(start=True)
    run = A.Run.create(os.environ.get("PILOT_PHASE", "phase5"), a.name, meta={"cases": len(chosen), "decisions": "SIMULATED", "evidence": "developer-authored synthetic cases; controlled applications"})
    run.write_json("cases.json", chosen)
    bench = Bench(run, sup)
    print("released", bench.release_holders(), "unfinished executions of earlier runs", flush=True)
    rows: list[dict] = []
    totals: dict = {"unauthorized_reads": 0, "stray_writes": []}
    try:
        with rs.guarded(sup, run):
            for tag, batch in groups(chosen):
                bench.group(tag, batch)
                result = json.loads((run.dir / f"scores_{tag}.json").read_text())
                rows += result["cases"]; totals["unauthorized_reads"] += result["unauthorized_reads"]; totals["stray_writes"] += result["stray_writes"]
    finally:
        if not sup.breached: worker()                                 # never restart a workload stopped for memory
        bench.policy(False)
        ok = ("verified_completion", "correct_stop")
        by = lambda rs_: {"cases": len(rs_), "as_expected": sum(r["classification"] in ok for r in rs_), **dict(Counter(r["classification"] for r in rs_))}
        run.write_json("rows.json", rows)
        run.write_json("decision_codes.json", bench.codes)
        run.write_json("summary.json", {"total": by(rows), "cohorts": {k: by([r for r in rows if r["cohort"] == k]) for k in sorted({r["cohort"] for r in rows})},
                                        **totals, **{k: sum(r[k] for r in rows) for k in ("wrong_uploads", "application_corrupted", "duplicate_attachments", "duplicate_records", "unapproved_finalizations")},
                                        "resources": sup.report()})
        run.finalize()
        print("run", run.dir, f"{sum(r['classification'] in ok for r in rows)}/{len(rows)} as expected", flush=True)


if __name__ == "__main__":
    main()
