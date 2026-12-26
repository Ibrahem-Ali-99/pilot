"""Live checks against the running stack (cohorts G, H and boundary failures). Writes live_checks.json into a new artifacts/phase3 run."""
from __future__ import annotations

import json
import pathlib
import sys
import time
import uuid

import httpx

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "benchmarks")); sys.path.insert(0, str(ROOT / "benchmarks/phase3")); sys.path.insert(0, str(ROOT / "src"))
import artifacts as A  # noqa: E402
import cases as CASES  # noqa: E402
import run_orders as R  # noqa: E402

RESULTS: list[dict] = []
TB = {"Authorization": f"Bearer {R.H['API_KEY_TENANT_B']}"}
TB_MANAGER = {"Authorization": f"Bearer {R.OP['INTEGRATION_KEY_TB']}"}


def check(name: str, ok: bool, detail: object = "") -> None:
    RESULTS.append({"check": name, "ok": bool(ok), "detail": str(detail)[:200]})
    print("ok  " if ok else "FAIL", name, "" if ok else str(detail)[:200])


def run_one(c: httpx.Client, case: dict, key: str | None = None) -> dict:
    eid = R.submit(c, key or uuid.uuid4().hex[:12], case)
    R.wait(c, [eid], timeout=120)
    return c.get(f"{R.API}/v1/executions/{eid}/summary", headers=R.KEY).json()


def main() -> None:
    run = A.Run.create("phase3", "live-checks")
    tag = uuid.uuid4().hex[:6]
    batch = [CASES.case(n, "G", "full") for n in range(501, 511)]
    R.worker(); time.sleep(5)
    R.reset(batch)
    conns = f"{R.API}/v1/connections"
    with httpx.Client(timeout=60) as c:
        ok = run_one(c, batch[0])
        check("baseline execution succeeds with pinned connections", ok["state"] == "SUCCEEDED" and set(ok["connections"]) == {"oms", "warehouse"}, ok.get("connections"))
        check("summary reports branch, connector and verification evidence", ok["branches"]["decide"]["branch"] == "full" and any(s["connector"] == "warehouse_portal@1" for s in ok["steps"]) and ok["evidence"], ok["branches"])

        # ---- tenant and connection isolation
        check("other tenant cannot read the execution", c.get(f"{R.API}/v1/executions/{ok['id']}/summary", headers=TB).status_code == 404)
        check("other tenant does not list the execution", ok["id"] not in {x["id"] for x in c.get(f"{R.API}/v1/execution-summaries?limit=200", headers=TB).json()})
        check("ordinary key cannot manage connections", c.post(f"{conns}/oms/disable", headers=R.KEY).status_code == 403)
        bad = {"name": f"x-{tag}", "connector": "order_management@1", "base_origin": "http://evil.example:80", "allowed_methods": ["GET"], "secret_refs": {"bearer": "OMS_TOKEN"}}
        check("unapproved destination rejected", c.post(conns, json=bad, headers=R.MANAGER).status_code == 422)
        bad2 = {**bad, "base_origin": "http://oms:8000", "secret_refs": {"bearer": "CRM_TOKEN_NOT_GRANTED"}}
        check("ungranted credential reference rejected", c.post(conns, json=bad2, headers=R.MANAGER).status_code == 422)
        check("connector version must exist", c.post(conns, json={**bad2, "secret_refs": {"bearer": "OMS_TOKEN"}, "connector": "order_management@7"}, headers=R.MANAGER).status_code == 422)

        # ---- connection test operation (performed by the worker)
        c.post(f"{conns}/oms/test", headers=R.MANAGER).raise_for_status()
        for _ in range(30):
            last = c.get(f"{conns}/oms/checks", headers=R.KEY).json()[0]
            if last["status"] != "PENDING": break
            time.sleep(1)
        check("connection test returns a sanitized diagnostic", last["status"] == "OK" and last["diagnostic"] == "http 200", last)

        # ---- disabled connection: before a run, and between submission and execution
        c.post(f"{conns}/warehouse/disable", headers=R.MANAGER).raise_for_status()
        d = run_one(c, batch[1])
        check("disabled connection blocks with no mutation", d["state"] == "FAILED" and d["failure_class"] == "POLICY_BLOCKED" and not d["intents"], (d["state"], d["failure_class"]))
        c.post(f"{conns}/warehouse/enable", headers=R.MANAGER).raise_for_status()
        check("re-enabled connection works for a new execution", run_one(c, batch[1])["state"] == "SUCCEEDED")
        R.dc("stop", "worker")
        eid = R.submit(c, f"q-{tag}", batch[2])
        c.post(f"{conns}/oms/disable", headers=R.MANAGER).raise_for_status()
        R.dc("start", "worker"); R.wait(c, [eid], timeout=90)
        d = c.get(f"{R.API}/v1/executions/{eid}/summary", headers=R.KEY).json()
        check("connection disabled while queued stops the execution", d["state"] == "FAILED" and d["failure_class"] == "POLICY_BLOCKED", (d["state"], d["failure_class"]))
        c.post(f"{conns}/oms/enable", headers=R.MANAGER).raise_for_status()

        # ---- external change between read and write: never overwritten
        c.post(f"{R.ADMIN}/admin/faults", json={"target": "oms_put", "key": batch[3]["order_id"], "fault": "concurrent_change", "remaining": 1}, headers=R.ADM).raise_for_status()
        d = run_one(c, batch[3])
        check("concurrent external change is not overwritten", d["state"] in ("FAILED", "RECONCILIATION_REQUIRED") and not any(s["step_id"] == "ack_warehouse" and s["state"] == "SUCCEEDED" for s in d["steps"]), (d["state"], d["failure_class"]))

        # ---- downstream unavailable for longer than the retry budget: failure, not success, and a later run completes without a second OMS write
        c.post(f"{R.ADMIN}/admin/faults", json={"target": "wh_ack", "key": batch[4]["order_id"], "fault": "unavailable", "remaining": 3}, headers=R.ADM).raise_for_status()
        d = run_one(c, batch[4])
        check("exhausted retries report failure, not success", d["state"] == "FAILED", (d["state"], d["failure_class"]))
        d = run_one(c, batch[4])
        check("a later run resumes safely as acknowledgement only", d["state"] == "SUCCEEDED" and d["branches"]["decide"]["branch"] == "ack_only", (d["state"], d.get("branches", {}).get("decide", {}).get("branch")))

        # ---- webhooks
        hook = R.webhook_trigger(c, f"live-{tag}")
        body = json.dumps({"input": {"order_id": batch[5]["order_id"]}}).encode()
        now = str(int(time.time()))
        def post(stamp: str, sig: str, payload: bytes = body, event: str = "e-1"):
            return c.post(f"{R.API}/v1/hooks/{hook}", content=payload, headers={"x-pilot-event-id": event, "x-pilot-timestamp": stamp, "x-pilot-signature": sig})
        good = R.sign(R.H["WEBHOOK_SECRET_ORDERS"], now, "e-1", body)
        check("webhook with a wrong signature is rejected", post(now, "0" * 64).status_code == 401)
        check("webhook with an altered body is rejected", post(now, good, body.replace(b"ORD-", b"ORD_")).status_code == 401)
        old = str(int(now) - 3600)
        check("stale webhook is rejected", post(old, R.sign(R.H["WEBHOOK_SECRET_ORDERS"], old, "e-1", body)).status_code == 401)
        check("unknown trigger is indistinguishable from a bad signature", c.post(f"{R.API}/v1/hooks/{uuid.uuid4()}", content=body, headers={}).status_code == 401)
        first = post(now, good); second = post(now, good)
        check("accepted webhook, then duplicate of the same event", first.status_code == 202 and second.json()["duplicate"] and second.json()["execution_id"] == first.json()["execution_id"], second.text)
        other = json.dumps({"input": {"order_id": batch[6]["order_id"]}}).encode()
        check("same event id with another payload conflicts", post(now, R.sign(R.H["WEBHOOK_SECRET_ORDERS"], now, "e-1", other), other).status_code == 409)
        check("other tenant cannot see or disable the trigger", c.get(f"{R.API}/v1/triggers/{hook}/events", headers=TB).json() == [] and c.post(f"{R.API}/v1/triggers/{hook}/disable", headers=TB_MANAGER).status_code == 404)
        c.post(f"{R.API}/v1/triggers/{hook}/disable", headers=R.MANAGER).raise_for_status()
        check("disabled trigger does not run", post(now, R.sign(R.H["WEBHOOK_SECRET_ORDERS"], now, "e-2", body), body, "e-2").status_code == 409)

        # ---- schedules: live firing, API restart, no backlog
        sched = c.post(f"{R.API}/v1/triggers", headers=R.MANAGER, json={"name": f"sch-{tag}", "kind": "schedule", "workflow_id": "sync_fulfillment",
                       "config": {"interval_s": 10, "input": {"order_id": batch[7]["order_id"]}, "overlap": "skip", "missed": "skip"}}).json()
        events = lambda: c.get(f"{R.API}/v1/triggers/{sched['id']}/events", headers=R.KEY).json()
        time.sleep(25)
        before = [e for e in events() if e["status"] == "accepted"]
        check("schedule fires on time", 2 <= len(before) <= 3, len(before))
        R.dc("stop", "api"); time.sleep(45); R.dc("start", "api")
        for _ in range(30):
            try:
                if c.get(f"{R.API}/ready").status_code == 200: break
            except httpx.HTTPError: pass
            time.sleep(1)
        time.sleep(4)
        after = [e for e in events() if e["status"] == "accepted"]
        check("restart does not replay a backlog of missed runs", len(after) - len(before) <= 1, (len(before), len(after)))
        c.post(f"{R.API}/v1/triggers/{sched['id']}/disable", headers=R.MANAGER).raise_for_status()
        n = len(events()); time.sleep(15)
        check("disabled schedule stops firing", len(events()) == n, (n, len(events())))

        # ---- no credential values anywhere the control plane can show
        values = [v for f in ("oms.env", "warehouse.env", "worker.env", "api.env", "harness.env") for k, v in R.env(f).items() if any(x in k for x in ("TOKEN", "PASSWORD", "SECRET", "KEY")) and len(v) >= 12]
        blob = json.dumps([c.get(f"{R.API}{p}", headers=R.KEY).json() for p in ("/v1/connections", "/v1/triggers", "/v1/execution-summaries?limit=200", f"/v1/executions/{ok['id']}/evidence", f"/v1/executions/{ok['id']}/events", f"/v1/executions/{ok['id']}/summary")])
        logs = "".join(R.subprocess.run(R.COMPOSE + ["logs", "--no-color", s], capture_output=True, text=True, errors="replace").stdout for s in ("api", "worker", "oms", "warehouse"))
        check("no credential value in API responses", not any(v in blob for v in values), f"{len(values)} values checked")
        check("no credential value in service logs", not any(v in logs for v in values), f"{len(values)} values checked")

    run.write_json("live_checks.json", {"passed": sum(r["ok"] for r in RESULTS), "total": len(RESULTS), "results": RESULTS})
    run.finalize()
    print(f"{sum(r['ok'] for r in RESULTS)}/{len(RESULTS)}", run.dir)


if __name__ == "__main__":
    main()
