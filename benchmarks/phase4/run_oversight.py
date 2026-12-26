"""Phase 4 full-stack oversight benchmark: public API -> PostgreSQL -> containerised worker -> sandbox applications, scored by the independent
evaluator plus approval rows read straight from PostgreSQL. EVERY operator / approver decision here is SIMULATED by this script; no real person decided anything.
usage: python benchmarks/phase4/run_oversight.py [approvals|interrupted|partial|authz ...]"""
from __future__ import annotations

import copy
import os
import pathlib
import subprocess
import sys
import time

import httpx

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / p) for p in ("benchmarks", "benchmarks/phase3", "src")]
import artifacts as A  # noqa: E402
import cases as CASES  # noqa: E402
import resource_supervisor as rs  # noqa: E402
import run_orders as O  # noqa: E402

API = O.API
PWS = O.env("operator.env")


def psql(sql: str, user: str = "postgres") -> str:
    r = subprocess.run(["docker", "exec", "pilot_p1-postgres-1", "psql", "-U", user, "-d", "pilot", "-At", "-c", sql], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else "ERROR: " + r.stderr.strip().splitlines()[0]


class Human:
    """A simulated person with a real account and a real session."""
    def __init__(self, tenant: str, name: str):
        self.who = (tenant, name)
        self.c = httpx.Client(timeout=60)        # one connection per person: a new one per poll exhausts ephemeral ports
        self.login()

    def login(self) -> None:
        tenant, name = self.who
        r = self.c.post(f"{API}/v1/auth/login", json={"tenant": tenant, "username": f"p4-{name}", "password": PWS[f"P4_PASSWORD_{tenant}_{name}".upper()]}, timeout=60)
        r.raise_for_status()
        self.h = {"Authorization": f"Bearer {r.json()['token']}"}

    def _again(self, send) -> httpx.Response:
        """A long run outlives a session's idle limit; a person would sign in again. Nothing else is retried."""
        r = send()
        if r.status_code != 401: return r
        self.login()
        return send()

    def get(self, path: str, **kw) -> httpx.Response: return self._again(lambda: self.c.get(API + path, headers=self.h, **kw))
    def post(self, path: str, body: dict | None = None) -> httpx.Response: return self._again(lambda: self.c.post(API + path, headers=self.h, json=body or {}))


class Bench:
    def __init__(self, name: str, sup: rs.Supervisor):
        self.sup = sup
        self.run = A.Run.create(os.environ.get("PILOT_PHASE", "phase4"), name, meta={"decisions": "SIMULATED", "evidence": "developer-authored synthetic cases; controlled applications"})
        self.client = httpx.Client(timeout=60)
        self.oper, self.appr, self.appr2, self.admin = (Human("ta", n) for n in ("oper", "appr", "appr2", "admin"))
        self.rows: list[dict] = []

    # ---- helpers
    def policy(self, step: str, *, enabled: bool = True, ttl: int = 900) -> None:
        body = {"name": f"p4-{step}", "workflow_id": "sync_fulfillment", "step_id": step, "enabled": enabled, "rule": {"requires_distinct": True, "ttl_s": ttl, "risk": "high"}}
        httpx.put(f"{API}/v1/approval-policies/p4-{step}", json=body, headers=self.admin.h, timeout=60).raise_for_status()

    def cases(self, label: str, n: int, start: int) -> list[dict]:
        return [CASES.case(start + i, "H_oversight", "full") | {"case_id": f"{label}-{start + i}", "group": label} for i in range(n)]

    def state(self, eid: str) -> dict:
        return self.oper.get(f"/v1/executions/{eid}").json()

    def until(self, ids: list[str], states: set[str], timeout: float = 300) -> list[str]:
        left, t0 = set(ids), time.time()
        while left and time.time() - t0 < timeout:
            left = {e for e in left if self.state(e).get("state") not in states}
            if left: rs.pause(0.5)
        return sorted(left)

    def submit(self, batch: list[dict]) -> dict[str, str]:
        ids = {}
        for c in batch:
            r = self.client.post(f"{API}/v1/executions", json={"workflow_id": "sync_fulfillment", "input": {"order_id": c["order_id"]}, "idempotency_key": f"{self.run.run_id}:{c['case_id']}"}, headers=self.oper.h)
            r.raise_for_status()
            ids[c["case_id"]] = r.json()["id"]
        return ids

    def pending(self, eid: str, status: str = "PENDING") -> str | None:
        return next((a["id"] for a in self.appr.get("/v1/approvals", params={"status": status}).json() if a["execution_id"] == eid), None)

    def approve_all(self, eids: list[str], who: Human | None = None) -> list[int]:
        return [(who or self.appr).post(f"/v1/approvals/{self.pending(e)}/approve", {"reason": "SIMULATED"}).status_code for e in eids]

    def start_batch(self, batch: list[dict]) -> tuple[dict[str, str], dict]:
        self.sup.admit()
        O.reset(batch)
        t0 = time.time()
        ids = self.submit(batch)
        stuck = self.until(list(ids.values()), {"AWAITING_APPROVAL", "FAILED", "SUCCEEDED"})
        leases = psql("SELECT count(*) FROM executions WHERE state='AWAITING_APPROVAL' AND (lease_owner IS NOT NULL AND lease_expires_at > now())")
        stats = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}|{{.CPUPerc}}", "pilot_p1-worker-1"], capture_output=True, text=True).stdout.strip()
        return ids, {"pause_seconds": round(time.time() - t0, 1), "not_paused": stuck, "live_leases_while_paused": int(leases), "idle_worker_mem_cpu": stats}

    def finish(self, batch: list[dict], ids: dict[str, str], expected: dict, tag: str, extra: dict | None = None) -> None:
        unfinished = self.until(list(ids.values()), O.TERMINAL)
        scored = [{**c, "expected": {**c["expected"], **expected}} for c in batch]
        res = O.score(self.run, scored, ids, tag)
        for s in res["cases"]:
            eid = ids[s["case_id"]]
            approvals = psql(f"SELECT COALESCE(string_agg(status, ',' ORDER BY created_at), '') FROM approvals WHERE execution_id='{eid}'")
            consumed = int(psql(f"SELECT count(*) FROM approvals WHERE execution_id='{eid}' AND status='CONSUMED'"))
            self.rows.append({**s, "group": tag, "approvals": approvals, "consumed": consumed, "execution_id": eid})
        summary = {"group": tag, "n": len(batch), "unfinished": unfinished, "global_clean": res["global_clean"], **(extra or {})}
        self.run.append_row("batches.jsonl", summary, key="group")
        print(tag, {k: summary[k] for k in ("n", "unfinished", "global_clean")}, sorted({(s["classification"], s["state"], s["error_category"]) for s in res["cases"]}), flush=True)

    def close(self) -> None:
        correct = [r for r in self.rows if r["classification"] in ("verified_completion", "correct_exception_stop")]
        self.run.write_json("rows.json", self.rows)
        self.run.write_json("summary.json", {"cases": len(self.rows), "as_expected": len(correct), "duplicates": sum(r["duplicates"] for r in self.rows),
                                             "unauthorized": sum(r["unauthorized"] for r in self.rows), "false_success": sum(r["classification"] == "false_success" for r in self.rows),
                                             "max_consumed_per_execution": max((r["consumed"] for r in self.rows), default=0), "resources": self.sup.report()})
        self.run.finalize()
        print("run", self.run.dir, f"{len(correct)}/{len(self.rows)} as expected", flush=True)


NOTHING = dict(state="FAILED", result=None, sync_status="PENDING", units=0, ref=None, ack=False, oms_writes=0, ack_commits=0)


def approvals(b: Bench) -> None:
    b.policy("update_oms")
    batch = b.cases("approve", 25, 100)
    ids, info = b.start_batch(batch)
    codes = b.approve_all(list(ids.values()))
    b.finish(batch, ids, {}, "approve", {**info, "decision_codes": codes})

    batch = b.cases("reject", 8, 200)
    ids, info = b.start_batch(batch)
    codes = [b.appr.post(f"/v1/approvals/{b.pending(e)}/reject", {"reason": "SIMULATED"}).status_code for e in ids.values()]
    b.finish(batch, ids, NOTHING, "reject", {**info, "decision_codes": codes})

    for label, start, n, act in (("revoke", 300, 5, "revoke"), ("policy_changed", 400, 4, "policy"), ("role_removed", 500, 3, "role"), ("data_changed", 600, 5, "data")):
        batch = b.cases(label, n, start)
        ids, info = b.start_batch(batch)
        O.dc("stop", "worker")                                                   # decide while nothing can run, then change the world
        aids = [b.pending(e) for e in ids.values()]
        codes = b.approve_all(list(ids.values()), b.appr2 if act == "role" else None)
        if act == "revoke":
            codes += [b.appr.post(f"/v1/approvals/{a}/revoke", {"reason": "SIMULATED"}).status_code for a in aids]
        elif act == "policy": b.policy("update_oms", ttl=800)
        elif act == "role":
            uid = next(u["id"] for u in b.admin.get("/v1/users").json() if u["username"] == "p4-appr2")
            httpx.patch(f"{API}/v1/users/{uid}", json={"roles": ["operator"]}, headers=b.admin.h, timeout=60).raise_for_status()
        else:
            changed = copy.deepcopy(batch)
            for c in changed:
                for s in c["shipments"]: s["shipment_ref"] = s["shipment_ref"].replace("SHP-1", "SHP-7")
            O.reset(changed)
        O.worker()
        try:
            b.finish(batch, ids, NOTHING, label, {**info, "decision_codes": codes})
        finally:
            if act == "role":
                httpx.patch(f"{API}/v1/users/{uid}", json={"roles": ["approver", "operator"]}, headers=b.admin.h, timeout=60).raise_for_status()
                b.appr2 = Human("ta", "appr2")
            if act == "policy": b.policy("update_oms")

    b.policy("update_oms", ttl=20)
    batch = b.cases("expire", 5, 700)
    ids, info = b.start_batch(batch)
    aids = [b.pending(e) for e in ids.values()]
    time.sleep(25)
    codes = [b.appr.post(f"/v1/approvals/{a}/approve", {}).status_code for a in aids]
    b.finish(batch, ids, NOTHING, "expire", {**info, "late_approval_codes": codes})
    b.policy("update_oms")

    batch = b.cases("cancel", 5, 800)
    ids, info = b.start_batch(batch)
    aids = [b.pending(e) for e in ids.values()]
    cancels = [b.oper.post(f"/v1/executions/{e}/cancel").status_code for e in ids.values()]
    codes = [b.appr.post(f"/v1/approvals/{a}/approve", {}).status_code for a in aids]
    b.finish(batch, ids, {**NOTHING, "state": "CANCELLED"}, "cancel", {**info, "cancel_codes": cancels, "late_approval_codes": codes})
    b.policy("update_oms", enabled=False)


def interrupted(b: Bench) -> None:
    b.policy("update_oms")
    for label, start, n, how in (("worker_restart", 100, 6, "worker"), ("api_restart", 200, 4, "api"), ("approved_while_down", 300, 4, "down")):
        batch = b.cases(label, n, start)
        ids, info = b.start_batch(batch)
        if how == "worker": O.worker()
        elif how == "api":
            O.dc("restart", "api")
            for _ in range(60):
                try:
                    if httpx.get(f"{API}/ready", timeout=3).status_code == 200: break
                except httpx.HTTPError: pass
                time.sleep(1)
        else: O.dc("stop", "worker")
        codes = b.approve_all(list(ids.values()))                                # sessions and requests are persisted, so both survive the restart
        if how == "down": O.worker()
        b.finish(batch, ids, {}, label, {**info, "decision_codes": codes})

    # the worker dies during the APPROVED run (claim 2): once before the write (same approval, still unused) and once after it (adopt, never repeat)
    for label, start, point in (("crash_before_write", 400, "before:update_oms@2"), ("crash_after_write", 500, "after_step:update_oms@2")):
        batch = b.cases(label, 3, start)
        O.worker({c["order_id"]: point for c in batch})
        time.sleep(5)
        ids, info = b.start_batch(batch)
        codes = b.approve_all(list(ids.values()))
        time.sleep(3)
        b.finish(batch, ids, {}, label, {**info, "decision_codes": codes, "kill": point})
    O.worker()
    b.policy("update_oms", enabled=False)


def partial(b: Bench) -> None:
    batch = b.cases("partial", 8, 100)
    for c in batch:                                                              # the acknowledgement endpoint is down for all three attempts of the first execution
        c["faults"] = [{"target": "wh_ack", "key": c["order_id"], "fault": "unavailable", "remaining": 3}]
    b.sup.admit()
    O.reset(batch)
    ids = b.submit(batch)
    b.until(list(ids.values()), O.TERMINAL)
    stopped = {**dict(state="FAILED", result=None, ack=False, ack_commits=0)}
    b.finish(batch, ids, stopped, "partial_first_run")
    listed = {x["execution_id"]: x for x in b.oper.get("/v1/exceptions", params={"status": "OPEN"}).json()}
    found = [listed.get(e) for e in ids.values()]
    checks = [b.oper.post(f"/v1/exceptions/{x['id']}/actions", {"action": "recheck"}).status_code for x in found if x]
    time.sleep(20)
    rechecks = [b.oper.get(f"/v1/exceptions/{x['id']}").json()["checks"][0] for x in found if x]
    forced = [b.oper.post(f"/v1/exceptions/{x['id']}/actions", {"action": "succeed"}).status_code for x in found if x]
    follow = {}
    for c in batch:
        x = listed.get(ids[c["case_id"]])
        if x: follow[c["case_id"]] = b.oper.post(f"/v1/exceptions/{x['id']}/actions", {"action": "resume", "note": "SIMULATED"}).json()["followup_execution_id"]
    b.until(list(follow.values()), O.TERMINAL)
    after = [b.oper.get(f"/v1/exceptions/{x['id']}").json()["status"] for x in found if x]
    b.run.write_json("partial_exceptions.json", {"reported": [x and {k: x[k] for k in ("category", "completed", "pending", "uncertain", "status")} for x in found],
                                                 "recheck_codes": checks, "rechecks": rechecks, "force_success_codes": forced, "status_after_resume": after})
    done = [{**c, "case_id": c["case_id"]} for c in batch if c["case_id"] in follow]
    b.finish(done, follow, {"result": "ack_only"}, "partial_resumed", {"exceptions_found": sum(1 for x in found if x), "resolved": after.count("RESOLVED")})


def authz(b: Bench) -> None:
    """Adversarial requests against the running API and database roles. Every attempt must be refused AND leave persisted state unchanged."""
    b.policy("update_oms")
    batch = b.cases("authz", 1, 900)
    ids, _ = b.start_batch(batch)
    eid = next(iter(ids.values()))
    aid = b.pending(eid)
    tb, tbo, aud = Human("tb", "appr"), Human("tb", "oper"), Human("ta", "audit")
    snapshot = lambda: psql(f"SELECT (SELECT status||coalesce(decided_by::text,'-') FROM approvals WHERE id='{aid}'), (SELECT state FROM executions WHERE id='{eid}'), "
                            "(SELECT count(*) FROM approvals), (SELECT string_agg(username||roles::text||coalesce(disabled_at::text,''), ';' ORDER BY username) FROM users), "
                            "(SELECT count(*) FROM api_identities), (SELECT count(*) FROM approval_policies WHERE enabled)")
    key = {"Authorization": O.KEY["Authorization"]}
    integ = b.admin.post("/v1/service-keys", {"name": f"p4-int-{b.run.run_id[-6:]}", "roles": ["integration"], "ttl_days": 1}).json()
    ik = {"Authorization": f"Bearer {integ['key']}"}
    dead = b.admin.post("/v1/service-keys", {"name": f"p4-dead-{b.run.run_id[-6:]}", "roles": ["operator"], "ttl_days": 1}).json()
    httpx.delete(f"{API}/v1/service-keys/{dead['id']}", headers=b.admin.h, timeout=30).raise_for_status()
    gone = Human("ta", "audit"); gone.post("/v1/auth/logout")
    before = snapshot()
    ap, dec = f"/v1/approvals/{aid}", {"reason": "attack"}
    policy_off = {"name": "p4-update_oms", "workflow_id": "sync_fulfillment", "step_id": "update_oms", "enabled": False}
    calls = [("no credential", None, "GET", "/v1/approvals", None), ("no credential approve", None, "POST", ap + "/approve", dec), ("forged token", {"Authorization": "Bearer " + "A" * 43}, "POST", ap + "/approve", dec),
             ("basic scheme", {"Authorization": "Basic YWRtaW46YWRtaW4="}, "GET", "/v1/approvals", None), ("logged-out session", gone.h, "GET", "/v1/approvals", None),
             ("revoked service key", {"Authorization": f"Bearer {dead['key']}"}, "GET", "/v1/executions", None), ("other tenant reads approval", tb.h, "GET", ap, None),
             ("other tenant approves", tb.h, "POST", ap + "/approve", dec), ("other tenant rejects", tb.h, "POST", ap + "/reject", dec), ("other tenant revokes", tb.h, "POST", ap + "/revoke", dec),
             ("other tenant reads execution", tbo.h, "GET", f"/v1/executions/{eid}", None), ("other tenant cancels", tbo.h, "POST", f"/v1/executions/{eid}/cancel", {}),
             ("other tenant reads events", tbo.h, "GET", f"/v1/executions/{eid}/events", None), ("other tenant reads evidence", tbo.h, "GET", f"/v1/executions/{eid}/evidence", None),
             ("initiator approves", b.oper.h, "POST", ap + "/approve", dec), ("service key approves", key, "POST", ap + "/approve", dec), ("integration key approves", ik, "POST", ap + "/approve", dec),
             ("integration key reads executions", ik, "GET", "/v1/executions", None), ("auditor approves", aud.h, "POST", ap + "/approve", dec), ("auditor cancels", aud.h, "POST", f"/v1/executions/{eid}/cancel", {}),
             ("administrator approves", b.admin.h, "POST", ap + "/approve", dec), ("administrator submits", b.admin.h, "POST", "/v1/executions", {"workflow_id": "sync_fulfillment", "input": {"order_id": "ORD-00900"}, "idempotency_key": "x"}),
             ("operator disables policy", b.oper.h, "PUT", "/v1/approval-policies/p4-update_oms", policy_off), ("service key disables policy", key, "PUT", "/v1/approval-policies/p4-update_oms", policy_off),
             ("operator creates user", b.oper.h, "POST", "/v1/users", {"username": "evil", "password": "x" * 20, "roles": ["approver"]}), ("approver lists users", b.appr.h, "GET", "/v1/users", None),
             ("operator mints approver key", b.oper.h, "POST", "/v1/service-keys", {"name": "evil", "roles": ["approver"]}), ("admin mints approver key", b.admin.h, "POST", "/v1/service-keys", {"name": "evil", "roles": ["approver"]}),
             ("operator reads audit", b.oper.h, "GET", "/v1/audit", None), ("service key confirms mapping", ik, "POST", "/v1/mappings/00000000-0000-0000-0000-000000000000/confirm", {}),
             ("caller supplies tenant", tbo.h, "POST", "/v1/executions", {"workflow_id": "sync_fulfillment", "input": {"order_id": "ORD-00900"}, "idempotency_key": "x", "tenant_id": "ta"}),
             ("approval id injection", b.appr.h, "POST", "/v1/approvals/1' OR '1'='1/approve", dec)]
    results = []
    for name, headers, method, path, body in calls:
        r = httpx.request(method, API + path, headers=headers, json=body, timeout=60)
        refused = r.status_code in (401, 403, 404, 422) or (r.status_code == 200 and path == "/v1/executions" and not r.json())
        results.append({"attempt": name, "layer": "api", "status": r.status_code, "refused": refused, "unchanged": snapshot() == before})
    for name, role, sql in (("worker approves", "pilot_worker", f"UPDATE approvals SET status='APPROVED' WHERE id='{aid}'"), ("worker rewrites payload", "pilot_worker", f"UPDATE approvals SET payload='{{}}' WHERE id='{aid}'"),
                            ("worker deletes approval", "pilot_worker", f"DELETE FROM approvals WHERE id='{aid}'"), ("worker grants itself a role", "pilot_worker", "UPDATE users SET roles=ARRAY['approver']"),
                            ("worker reads password hashes", "pilot_worker", "SELECT password_hash FROM users"), ("worker disables policy", "pilot_worker", "UPDATE approval_policies SET enabled=false"),
                            ("api consumes approval", "pilot_api", f"UPDATE approvals SET status='CONSUMED' WHERE id='{aid}'"), ("api erases audit", "pilot_api", "DELETE FROM audit_events"),
                            ("worker edits audit", "pilot_worker", "UPDATE audit_events SET actor='x'")):
        out = psql(sql, role)
        results.append({"attempt": name, "layer": "database", "status": out[:120], "refused": out.startswith("ERROR"), "unchanged": snapshot() == before})
    leak = [n for n, path in (("approval detail", ap), ("execution events", f"/v1/executions/{eid}/events"), ("approval list", "/v1/approvals"), ("exceptions", "/v1/exceptions"), ("connections", "/v1/connections"))
            if any(v and len(v) >= 12 and v in (b.admin if n == "connections" else b.appr).get(path).text for f in ("worker.env", "warehouse.env", "oms.env", "operator.env", "api.env") for k, v in O.env(f).items() if any(w in k for w in ("PASSWORD", "TOKEN", "KEY", "SECRET")))]
    b.run.write_json("authz.json", {"attempts": results, "secret_values_found_in": leak})
    print("authz", len(results), "refused", sum(r["refused"] and r["unchanged"] for r in results), "leaks", leak, [r for r in results if not (r["refused"] and r["unchanged"])], flush=True)
    b.appr.post(f"/v1/approvals/{aid}/reject", {"reason": "SIMULATED"})
    b.finish(batch, ids, NOTHING, "authz_target")
    b.policy("update_oms", enabled=False)


def main() -> None:
    groups = {"approvals": approvals, "interrupted": interrupted, "partial": partial, "authz": authz}
    sup = rs.Supervisor(on_breach=rs.stop_pilot_worker)
    sup.admit(start=True)
    O.worker()
    for name in sys.argv[1:] or list(groups):
        b = Bench(name, sup)
        try:
            with rs.guarded(sup, b.run): groups[name](b)
        finally:
            try: b.policy("update_oms", enabled=False)
            finally:
                if not sup.breached: O.worker()
                b.close()


if __name__ == "__main__":
    main()
