"""Host-side benchmark harness: privileged sandbox reset/fault planning, API submission, polling. Holds harness credentials (NOT available to the worker)."""
from __future__ import annotations

import json, pathlib, subprocess, sys, time
import httpx

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import pilot_deploy as D  # noqa: E402
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import resource_supervisor  # noqa: E402
SEC = D.SECRETS
COMPOSE = D.compose()
env = lambda n: dict(l.strip().split("=", 1) for l in (SEC / n).read_text().splitlines() if "=" in l)
H = env("harness.env")
API, CRM_ADMIN, PORTAL_ADMIN = D.url("api"), D.url("crm"), D.url("portal")
ADM = {"X-Admin-Token": H["SANDBOX_ADMIN_TOKEN"]}
KEY = {"ta": H["API_KEY_TENANT_A"], "tb": H["API_KEY_TENANT_B"]}
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED", "RECONCILIATION_REQUIRED"}


def reset(seed: dict | None = None, faults: list[dict] | None = None):
    r = httpx.post(f"{CRM_ADMIN}/admin/reset", json=seed or {}, headers=ADM, timeout=60); r.raise_for_status()
    for f in faults or []:
        httpx.post(f"{PORTAL_ADMIN}/admin/faults", json=f, headers=ADM, timeout=30).raise_for_status()


def submit(customer_id: str, key: str, tenant="ta", version=None, client: httpx.Client | None = None) -> dict:
    c = client or httpx
    r = c.post(f"{API}/v1/executions", json={"workflow_id": "register_customer", "version": version, "input": {"customer_id": customer_id}, "idempotency_key": key},
               headers={"Authorization": f"Bearer {KEY[tenant]}"}, timeout=30)
    return {"status": r.status_code, **(r.json() if r.headers.get("content-type", "").startswith("application/json") else {})}


def get(eid: str, tenant="ta") -> dict:
    return httpx.get(f"{API}/v1/executions/{eid}", headers={"Authorization": f"Bearer {KEY[tenant]}"}, timeout=30).json()


def wait(eids: list[str], tenant="ta", timeout=300, accept=TERMINAL) -> dict:
    t0, pending, done = time.time(), set(eids), {}
    with httpx.Client(headers={"Authorization": f"Bearer {KEY[tenant]}"}, timeout=30) as c:
        while pending and time.time() - t0 < timeout:
            for e in list(pending):
                j = c.get(f"{API}/v1/executions/{e}").json()
                if j.get("state") in accept: done[e] = j; pending.discard(e)
            if pending: resource_supervisor.pause(0.5)
    return done


def dc(*args, **kw):
    return subprocess.run(COMPOSE + list(args), capture_output=True, text=True, **kw)
