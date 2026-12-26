"""Host-side security checks against the REAL stack: tenant isolation, auth, loopback binding, secret redaction in persisted evidence,
plus the in-container isolation probe. Writes security_results.json into a new artifacts/phase2c/ run (or PILOT_ARTIFACT_DIR)."""
from __future__ import annotations

import json, pathlib, socket, subprocess, sys, time
import httpx

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import harness as h
from leakscan import find_leaks, kind_of
sys.path.insert(0, str(h.ROOT / "src"))

import os as _os
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1])); import artifacts
R: list[dict] = []
rec = lambda name, ok, detail="": R.append({"check": name, "passed": bool(ok), "detail": str(detail)[:200]})
A = {"Authorization": f"Bearer {h.KEY['ta']}"}; B = {"Authorization": f"Bearer {h.KEY['tb']}"}


def psql(sql: str) -> str:
    r = subprocess.run(["docker", "exec", h.D.container("postgres"), "psql", "-U", "postgres", "-d", "pilot", "-v", "ON_ERROR_STOP=1", "-Atc", sql], capture_output=True, text=True)
    if r.returncode: raise RuntimeError(f"security query failed (psql exit {r.returncode})")     # an unanswered scan must never read as clean; the SQL holds secrets, so it is not echoed
    return r.stdout.strip()


def api_checks():
    base = h.API
    rec("api_no_key_rejected", httpx.get(f"{base}/v1/executions").status_code == 401)
    rec("api_bad_key_rejected", httpx.get(f"{base}/v1/executions", headers={"Authorization": "Bearer nope"}).status_code == 401)
    h.reset({}); r = h.submit("SRC-0200", f"sec-{int(time.time())}", "ta"); eid = r["id"]; h.wait([eid])
    rec("api_owner_can_read", httpx.get(f"{base}/v1/executions/{eid}", headers=A).status_code == 200)
    for ep in ("", "/steps", "/events", "/evidence"):
        rec(f"xtenant_get{ep or '_execution'}_404", httpx.get(f"{base}/v1/executions/{eid}{ep}", headers=B).status_code == 404)
    rec("xtenant_cancel_404", httpx.post(f"{base}/v1/executions/{eid}/cancel", headers=B).status_code == 404)
    rec("xtenant_resume_not_possible", httpx.post(f"{base}/v1/executions/{eid}/resume-reconciliation", headers=B).status_code in (404, 409))
    lst = httpx.get(f"{base}/v1/executions?limit=500", headers=B).json()
    rec("xtenant_list_excludes_other_tenant", all(e["tenant_id"] == "tb" for e in lst) and eid not in [e["id"] for e in lst])
    rec("caller_supplied_tenant_rejected", httpx.post(f"{base}/v1/executions", headers=A, json={"workflow_id": "register_customer", "input": {"customer_id": "SRC-0201"}, "idempotency_key": "tenant-field-0001", "tenant_id": "tb"}).status_code == 422)
    rec("xtenant_publish_404", httpx.post(f"{base}/v1/workflows/register_customer/versions/999/publish", headers=B).status_code == 404)
    from pilot.workflows.registration import definition_dict
    d = definition_dict(); d["steps"][0]["connection"] = "evil_conn"
    rv = httpx.post(f"{base}/v1/workflows", headers=A, json=d); rec("workflow_unauthorized_connection_rejected", rv.status_code == 422 and "UNAUTHORIZED_CONNECTION" in rv.text, rv.text[:120])
    d2 = definition_dict(); d2["steps"].append({"id": "x", "action": "shell.exec", "cmd": "id"})
    rv = httpx.post(f"{base}/v1/workflows", headers=A, json=d2); rec("workflow_arbitrary_code_node_rejected", rv.status_code == 422, rv.status_code)
    k = f"idem-{int(time.time())}"
    a1 = h.submit("SRC-0202", k, "ta"); a2 = h.submit("SRC-0203", k, "ta")
    rec("idempotency_key_conflict_409", a1["status"] == 202 and a2["status"] == 409, f"{a1['status']},{a2['status']}")
    a3 = h.submit("SRC-0202", k, "ta"); rec("idempotency_replay_same_execution", a3["status"] == 202 and a3["id"] == a1["id"] and a3["created"] is False)
    rec("api_error_bodies_no_internal_detail", "Traceback" not in httpx.get(f"{base}/v1/executions/not-a-uuid", headers=A).text)
    ports = subprocess.run(["docker", "port", h.D.container("api")], capture_output=True, text=True).stdout
    rec("api_published_loopback_only", f"127.0.0.1:{h.D.port('api')}" in ports and "0.0.0.0" not in ports, ports.strip())
    lan = [ip for ip in socket.gethostbyname_ex(socket.gethostname())[2] if not ip.startswith("127.")]
    def conn(ip, port):
        try: socket.create_connection((ip, port), 2).close(); return True
        except Exception: return False
    rec("api_not_reachable_on_lan_address", not any(conn(ip, h.D.port("api")) for ip in lan), f"lan={len(lan)} addresses tried")
    for name in ("postgres", "crm_admin", "portal_admin"):
        ports = subprocess.run(["docker", "port", h.D.container(name.split("_")[0])], capture_output=True, text=True).stdout
        rec(f"{name}_published_loopback_only", "0.0.0.0" not in ports and "127.0.0.1" in ports, ports.strip()[:100])
    rec("sandbox_admin_requires_token", httpx.post(f"{h.CRM_ADMIN}/admin/reset", json={}).status_code in (403, 422), "")


SCANNED_TABLES = ["execution_events", "evidence", "step_executions", "step_attempts", "operation_intents", "reconciliation_records", "executions"]


def redaction_scan():
    needles = {}
    for f in ("worker.env", "harness.env", "crm.env", "portal.env", "evaluator.env"):
        for k, v in h.env(f).items():
            if any(t in k for t in ("TOKEN", "PASSWORD", "KEY", "SENTINEL", "SECRET")) and len(v) >= 8 and not k.startswith("PILOT_"): needles[k] = v
    tables = SCANNED_TABLES
    leaked = find_leaks(needles, tables, psql)
    rec("secrets_absent_from_persisted_execution_data", not leaked,
        f"{len(needles)} secret values x {len(tables)} tables; leaks={[(kind_of(k), k, t, n) for k, t, n in leaked]}")
    rec("no_screenshot_or_trace_evidence_stored", psql("select count(*) from evidence where kind in ('screenshot','trace')") == "0")
    rec("evidence_has_retention_expiry", psql("select count(*) from evidence where expires_at <= created_at") == "0")
    logs = subprocess.run(["docker", "logs", h.D.container("worker")], capture_output=True, text=True); blob = logs.stdout + logs.stderr
    rec("secrets_absent_from_worker_logs", not any(v in blob for v in needles.values()))
    apil = subprocess.run(["docker", "logs", h.D.container("api")], capture_output=True, text=True); blob = apil.stdout + apil.stderr
    rec("secrets_absent_from_api_logs", not any(v in blob for v in needles.values()))


def probe():
    r = subprocess.run(["docker", "exec", "-i", "-e", f"PILOT_NET={h.D.NET}", "-e", f"PILOT_PORT_BASE={h.D.PORT_BASE}", h.D.container("worker"), "python", "-"], input=(pathlib.Path(__file__).parent / "probe_isolation.py").read_text(), capture_output=True, text=True, env={**__import__("os").environ, "MSYS_NO_PATHCONV": "1"})
    rows = json.loads(r.stdout) if r.stdout.strip().startswith("[") else [{"check": "probe_ran", "passed": False, "detail": r.stderr[-200:]}]
    hits = {n: sum(1 for l in (subprocess.run(["docker", "logs", h.D.container(n)], capture_output=True, text=True)).stdout.splitlines() if "HONEYPOT_HIT" in l) for n in ("honeypot_work", "honeypot_off")}
    rows.append({"check": "honeypots_received_no_http_requests", "passed": sum(hits.values()) == 0, "detail": str(hits)})
    return rows


if __name__ == "__main__":
    ART = (h.ROOT / _os.environ["PILOT_ARTIFACT_DIR"]) if _os.environ.get("PILOT_ARTIFACT_DIR") else artifacts.Run.create("phase5", "security").dir
    api_checks(); redaction_scan(); probe_rows = probe()
    out = {"generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "api_and_data_checks": R, "container_isolation_probe": probe_rows,
           "totals": {"passed": sum(r["passed"] for r in R + probe_rows), "total": len(R) + len(probe_rows)}}
    import sys as _s; _s.path.insert(0, str(h.ROOT / "benchmarks")); import guard; guard.check(ART / "security_results.json").write_text(json.dumps(out, indent=1))
    for r in R + probe_rows:
        if not r["passed"]: print("FAIL", r["check"], r["detail"])
    print(out["totals"])
