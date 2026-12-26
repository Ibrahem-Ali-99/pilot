"""Demonstration data and scenarios for the three workflows, in the dedicated `demo` tenant.

  python scripts/pilot_demo.py seed                 load synthetic demonstration records into the sandbox applications
  python scripts/pilot_demo.py validate             check the seeded records, documents, workflows, connections and policy
  python scripts/pilot_demo.py run [--scenario S]   submit scenarios through the public API (approvals are left PENDING)
  python scripts/pilot_demo.py approve --simulated  decide pending demo approvals with the demo approver account
  python scripts/pilot_demo.py reset                cancel unfinished demo executions and restore the demonstration records

Only demonstration rows (SRC-7xxx, ORD-7xxxx, SUP-7xxx) are ever replaced. PILOT execution history is never deleted."""
import argparse
import hashlib
import json
import pathlib
import subprocess
import sys
import time

import httpx

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("scripts", "sandbox/common", "benchmarks", "benchmarks/phase3", "benchmarks/phase5")]
import pilot_deploy as D  # noqa: E402
from sandbox_data import synth_customer  # noqa: E402
from supplier_data import document_row, synth_supplier  # noqa: E402

MANIFEST = ROOT / ".data" / "demo_manifest.json"
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED", "RECONCILIATION_REQUIRED"}


def records() -> dict:
    """Deterministic. `scenarios` maps each record to what a controlled run is expected to show (not a result)."""
    import cases as orders_cases
    scenarios: dict[str, dict] = {}
    customers, preexisting = [], []
    for i in range(30):
        n = 7001 + i
        c = {**synth_customer(n), "approval_status": "approved"}
        kind = "already_registered" if i in (24, 25) else "not_approved" if i in (26, 27) else "conflicting_record" if i in (28, 29) else "new"
        if kind == "not_approved": c["approval_status"] = "pending"
        if kind == "already_registered": preexisting.append(c)
        if kind == "conflicting_record": preexisting.append({**c, "name": c["name"] + " JR"})
        customers.append(c)
        scenarios[c["source_id"]] = {"workflow": "register_customer", "input": {"customer_id": c["source_id"]}, "scenario": kind}
    orders, shipments = [], []
    kinds = ["full"] * 22 + ["partial"] * 6 + ["no_shipment"] * 4 + ["already_synced"] * 4 + ["over_fulfilled"] * 2 + ["unknown_sku"] * 2
    for i, kind in enumerate(kinds):
        case = orders_cases.case(70001 + i, "demo", kind)
        orders.append(case["order"]); shipments += case["shipments"]
        scenarios[case["order_id"]] = {"workflow": "sync_fulfillment", "input": {"order_id": case["order_id"]}, "scenario": kind}
    suppliers, profiles = [], []
    for i in range(30):
        n = 7001 + i
        s = {**synth_supplier(n), "tenant": "demo", "approval_status": "approved"}
        kind = ("already_registered" if i in (20, 21) else "required_document_missing" if i in (22, 23) else "conflicting_attachment" if i in (24, 25)
                else "identity_conflict" if i in (26, 27) else "not_approved" if i in (28, 29) else "new")
        docs = [{"doc_type": t} for t in ["registration_certificate", "tax_certificate", "bank_letter", "insurance_certificate"][: 3 + i % 2]]
        if kind == "required_document_missing": docs = [docs[0], docs[2]]
        if kind == "not_approved": s["approval_status"] = "pending"
        ref = s["supplier_id"]
        if kind in ("already_registered", "conflicting_attachment"):
            held = docs if kind == "already_registered" else [{"doc_type": "registration_certificate", "version": 9}]
            profiles.append({"owner": ref, "supplier_ref": ref, "fields": s, "status": "REGISTERED" if kind == "already_registered" else "DRAFT", "contact": True, "docs": held})
        if kind == "identity_conflict": profiles.append({"owner": ref, "supplier_ref": ref, "fields": {**s, "legal_name": "Somebody Else Ltd"}, "status": "DRAFT", "contact": True, "docs": []})
        suppliers.append({"supplier": s, "docs": docs})
        scenarios[ref] = {"workflow": "register_supplier", "input": {"supplier_id": ref}, "scenario": kind}
    return {"customers": customers, "portal_customers": preexisting, "orders": orders, "shipments": shipments, "suppliers": suppliers, "profiles": profiles, "scenarios": scenarios}


def admin(service: str, path: str, body: dict) -> None:
    token = D.env("harness.env")["SANDBOX_ADMIN_TOKEN"]
    httpx.post(f"{D.url(service)}{path}", json=body, headers={"X-Admin-Token": token}, timeout=120).raise_for_status()


def api() -> httpx.Client:
    return httpx.Client(base_url=D.url("api"), headers={"Authorization": f"Bearer {D.env('harness.env')['API_KEY_TENANT_DEMO']}"}, timeout=60)


# Runs in the worker container: it is on the internal network and already holds the application credentials, which never leave it.
READER = """import hashlib, json, os, sys, httpx
APPS = {"crm": "SECRET_CRM_TOKEN", "oms": "SECRET_OMS_TOKEN", "procurement": "SECRET_PROC_TOKEN_DEMO"}
out = []
with httpx.Client(timeout=60, trust_env=False) as c:
    for app, path in json.load(sys.stdin):
        r = c.get(f"http://{app}:8000{path}", headers={"Authorization": "Bearer " + os.environ[APPS[app]]})
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else None
        out.append({"status": r.status_code, "json": body, "sha256": hashlib.sha256(r.content).hexdigest()})
print(json.dumps(out))
"""


def read_applications(requests: list[tuple[str, str]]) -> list[dict]:
    """GET each (application, path) through the application's own authorized interface."""
    r = subprocess.run(["docker", "exec", "-i", D.container("worker"), "python", "-c", READER], input=json.dumps(requests), capture_output=True, text=True, timeout=600)
    if r.returncode: sys.exit(f"cannot read the applications: {r.stderr.strip().splitlines()[-1:]}")
    return json.loads(r.stdout)


def seed() -> dict:
    r = records()
    admin("crm", "/admin/demo/load", {k: r[k] for k in ("customers", "portal_customers", "orders", "shipments")})
    admin("procurement", "/admin/suppliers/purge", {"demo": True})
    admin("procurement", "/admin/suppliers/load", {"suppliers": r["suppliers"], "profiles": r["profiles"]})
    counts = {"customers": len(r["customers"]), "orders": len(r["orders"]), "suppliers": len(r["suppliers"]), "documents": sum(len(s["docs"]) for s in r["suppliers"])}
    MANIFEST.parent.mkdir(exist_ok=True)
    MANIFEST.write_text(json.dumps({"counts": counts, "scenarios": r["scenarios"], "sha256": hashlib.sha256(json.dumps(r, sort_keys=True).encode()).hexdigest()}, indent=1), encoding="utf-8")
    print("seeded", counts)
    return counts


def expected_state(r: dict) -> dict[str, dict[str, list[dict]]]:
    """Every persisted demonstration row the seed must produce, in the shape of the sandbox export."""
    out: dict[str, dict[str, list[dict]]] = {name: {} for name in (
        "crm.customers", "portal.customers", "oms.orders", "warehouse.shipments", "procurement.suppliers", "procurement.documents",
        "supplier_portal.profiles", "supplier_portal.documents")}

    def add(table: str, key: str, row: dict) -> None:
        out[table].setdefault(key, []).append(row)

    def pick(source: dict, names: str) -> dict:
        return {n: source[n] for n in names.split()}

    person = "source_id name email phone company category address"
    for c in r["customers"]:
        add("crm.customers", c["source_id"], {**pick(c, person), "approval_status": c["approval_status"], "external_ref": None, "ext_ref_updated_at": None})
    for c in r["portal_customers"]:
        add("portal.customers", c["source_id"], {**pick(c, person), "email_norm": c["email"].lower(), "registration_id": "REG-90" + c["source_id"][4:], "active": 1, "notes": ""})
    for o in r["orders"]:
        add("oms.orders", o["order_id"], {"order_id": o["order_id"], "status": o.get("status", "approved"), "customer": o.get("customer", "Demo Buyer"), "lines": json.dumps(o["lines"]),
                                          "sync_status": o.get("sync_status", "PENDING"), "shipment_ref": o.get("shipment_ref"), "fulfilled": json.dumps(o.get("fulfilled", [])), "version": 1})
    for x in r["shipments"]:
        add("warehouse.shipments", x["order_id"], {"order_id": x["order_id"], "shipment_ref": x["shipment_ref"], "status": x.get("status", "Shipped"),
                                                   "lines": json.dumps(x["lines"]), "ack": int(x.get("ack", False)), "shown_order_id": x.get("shown_order_id")})

    def stored(owner: str, spec: dict) -> dict:
        d = document_row(owner, spec)
        digest = hashlib.sha256(d.pop("content")).hexdigest()
        return {**d, "content_sha256": digest}

    supplier = "supplier_id legal_name trading_name tax_id country contact_name email phone address"
    for item in r["suppliers"]:
        s = item["supplier"]
        add("procurement.suppliers", s["supplier_id"], {**pick(s, supplier), "tenant": s["tenant"], "approval_status": s["approval_status"], "onboarding_status": "pending",
                                                        "registration_id": s.get("registration_id")})
        for spec in item["docs"]:
            d = stored(s["supplier_id"], spec)
            add("procurement.documents", f"{s['supplier_id']}/{d['doc_id']}", d)
    for p in r["profiles"]:
        ref, f = p["supplier_ref"], p["fields"]
        add("supplier_portal.profiles", ref, {"supplier_ref": ref, **pick(f, "legal_name trading_name tax_id country contact_name email phone address"), "status": p["status"],
                                              "registration_id": f"SREG-PRE-{ref[4:]}" if p["status"] == "REGISTERED" else None, "revision": 1})
        for spec in p["docs"]:
            d = stored(p["owner"], spec)
            add("supplier_portal.documents", ref, {"supplier_ref": ref, **pick(d, "doc_type filename content_type size sha256 content_sha256")})
    return out


def state_problems(expected: dict, actual: dict) -> list[str]:
    """One line per record that is missing, altered (with the differing fields) or not part of the seed."""
    problems: list[str] = []
    order = lambda rows: sorted(rows, key=lambda row: json.dumps(row, sort_keys=True))  # noqa: E731
    for table, want in expected.items():
        have = actual.get(table, {})
        for key in sorted(want.keys() | have.keys()):
            if key not in have: problems.append(f"{table} {key}: missing")
            elif key not in want: problems.append(f"{table} {key}: not part of the seed")
            elif order(want[key]) != order(have[key]):
                if len(want[key]) != len(have[key]):
                    problems.append(f"{table} {key}: {len(have[key])} rows instead of {len(want[key])}"); continue
                fields = sorted({f for a, b in zip(order(want[key]), order(have[key]), strict=True) for f in a.keys() | b.keys() if a.get(f) != b.get(f)})
                problems.append(f"{table} {key}: {', '.join(fields)}")
    return problems


def read_state() -> dict:
    token = D.env("harness.env")["SANDBOX_ADMIN_TOKEN"]
    r = httpx.get(f"{D.url('crm')}/admin/demo/export", headers={"X-Admin-Token": token}, timeout=120)
    r.raise_for_status()
    return r.json()


def validate() -> list[str]:
    """Reads back through the applications' own authorized interfaces. Returns problems; empty means the seed is intact."""
    r = records()
    problems = state_problems(expected_state(r), read_state()["demo"])
    ids = [item["supplier"]["supplier_id"] for item in r["suppliers"]]
    listed, *answers = read_applications([("procurement", "/suppliers?status=approved&limit=200"), *[("procurement", f"/suppliers/{sid}/documents") for sid in ids]])
    approved = len((listed["json"] or {}).get("suppliers", []))
    if approved != sum(s["supplier"]["approval_status"] == "approved" for s in r["suppliers"]): problems.append(f"approved suppliers listed: {approved}")
    contents: list[tuple[str, dict]] = []
    for sid, item, answer in zip(ids, r["suppliers"], answers, strict=True):
        docs = (answer["json"] or {}).get("documents", [])
        want = {d["doc_type"]: d["sha256"] for d in (document_row(sid, s) for s in item["docs"])}
        if {d["doc_type"]: d["sha256"] for d in docs} != want: problems.append(f"{sid}: documents differ from the seed")
        contents += [(sid, d) for d in docs]
    for (sid, d), got in zip(contents, read_applications([("procurement", f"/suppliers/{sid}/documents/{d['doc_id']}/content") for sid, d in contents]), strict=True):
        if got["sha256"] != d["sha256"]: problems.append(f"{sid}: {d['doc_type']} bytes differ")
    wanted = [("crm", f"/customers/{c['source_id']}", f"{c['source_id']}: customer missing") for c in r["customers"]]
    wanted += [("oms", f"/orders/{o['order_id']}", f"{o['order_id']}: order missing") for o in r["orders"]]
    problems += [w[2] for w, got in zip(wanted, read_applications([(app, path) for app, path, _ in wanted]), strict=True) if got["status"] != 200]
    with api() as c:
        published = {w["workflow_id"] for w in c.get("/v1/catalog/workflows").json()}
        if published != {"register_customer", "sync_fulfillment", "register_supplier"}: problems.append(f"published workflows: {sorted(published)}")
        connections = {x["name"] for x in c.get("/v1/connections").json() if x["status"] == "active"}
        if connections != {"crm", "portal", "oms", "warehouse", "procurement", "supplier_portal"}: problems.append(f"active connections: {sorted(connections)}")
        if not any(p["workflow_id"] == "register_supplier" and p["enabled"] for p in c.get("/v1/approval-policies").json()): problems.append("supplier approval policy is not enabled")
    print("seed intact" if not problems else "\n".join(problems))
    return problems


def run(names: list[str] | None, limit: int | None) -> dict[str, dict]:
    scenarios = records()["scenarios"]
    chosen = [(k, v) for k, v in scenarios.items() if not names or k in names or v["scenario"] in names or v["workflow"] in names]
    if limit: chosen = chosen[:limit]
    stamp = time.strftime("%Y%m%d%H%M%S")
    out: dict[str, dict] = {}
    with api() as c:
        for key, s in chosen:
            r = c.post("/v1/executions", json={"workflow_id": s["workflow"], "input": s["input"], "idempotency_key": f"demo-{stamp}-{key}"}); r.raise_for_status()
            out[key] = {"execution_id": r.json()["id"], "workflow": s["workflow"], "scenario": s["scenario"]}
        left, t0 = set(out), time.time()
        while left and time.time() - t0 < 1500:
            for key in list(left):
                e = c.get(f"/v1/executions/{out[key]['execution_id']}").json()
                if e["state"] in TERMINAL | {"AWAITING_APPROVAL"}:
                    out[key].update(state=e["state"], result=(e["output"] or {}).get("result"), error=e["error_category"]); left.discard(key)
            if left: time.sleep(1)
    for key, v in out.items(): print(key, v["workflow"], v["scenario"], "->", v.get("state", "STILL RUNNING"), v.get("result") or v.get("error") or "")
    return out


def approve() -> int:
    op = D.env("operator.env")
    base = D.url("api")
    token = httpx.post(f"{base}/v1/auth/login", json={"tenant": "demo", "username": "demo-appr", "password": op["P5_PASSWORD_DEMO_APPR"]}, timeout=60).json()["token"]
    h, done = {"Authorization": f"Bearer {token}"}, 0
    for a in httpx.get(f"{base}/v1/approvals", params={"status": "PENDING"}, headers=h, timeout=60).json():
        r = httpx.post(f"{base}/v1/approvals/{a['id']}/approve", json={"reason": "SIMULATED demonstration decision"}, headers=h, timeout=60)
        print(a["business_key"], r.status_code); done += r.status_code == 200
    print(f"{done} approvals decided (simulated; no person reviewed them)")
    return done


def reset() -> None:
    with api() as c:
        for state in ("AWAITING_APPROVAL", "RECONCILIATION_REQUIRED", "PENDING", "RETRY_WAIT", "RUNNING"):
            for e in c.get("/v1/executions", params={"state": state, "limit": 500}).json(): c.post(f"/v1/executions/{e['id']}/cancel")
    seed()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["seed", "validate", "run", "approve", "reset"])
    ap.add_argument("--scenario", nargs="*", help="record ids, scenario names or workflow ids"); ap.add_argument("--limit", type=int); ap.add_argument("--simulated", action="store_true")
    a = ap.parse_args()
    if a.command == "seed": seed()
    elif a.command == "validate": sys.exit(1 if validate() else 0)
    elif a.command == "run": run(a.scenario, a.limit)
    elif a.command == "approve":
        if not a.simulated: sys.exit("approve decides without a person; pass --simulated to acknowledge that")
        approve()
    else: reset()


if __name__ == "__main__":
    main()
