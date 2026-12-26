"""The owner's own evaluation: your records, your approve/reject decisions, and what the applications really hold afterwards.

  python scripts/owner_eval.py setup                        create your approver account (you type the password; it is not stored)
  python scripts/owner_eval.py prepare                      create 10 supplier requests that wait for your decision
  python scripts/owner_eval.py review                       see each request and approve or reject it in the terminal
                                                            (the web interface does the same)
  python scripts/owner_eval.py add supplier|customer|order  enter a record of your own and submit it
  python scripts/owner_eval.py results                      what was actually written, next to what you decided

`--simulated` runs `review` and `add` with the demo test account and answers by itself. It is for testing these commands only:
its decisions go to a separate file, are labelled SIMULATED and are never your results. Synthetic data only."""
from __future__ import annotations

import argparse
import getpass
import json
import pathlib
import sys
import time

import httpx

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("scripts", "sandbox/common")]
import pilot_deploy as D  # noqa: E402
from supplier_data import document_row, synth_supplier  # noqa: E402

HOME = ROOT / ".data" / "owner_eval"
ACCOUNT = "demo-owner"
DONE = ("SUCCEEDED", "FAILED", "CANCELLED", "RECONCILIATION_REQUIRED")
RULES = """House rules (reject a request that breaks any of them):
  1. The tax number starts with the two-letter code of the supplier's country.
  2. Every document names this supplier, not another company.
  3. No other supplier in this batch has the same tax number.
  4. The contact e-mail is not on a free-mail domain (freemail.example).
  5. The address is a street address, not only a post-office box."""
BREAKS = {2: "tax number does not match the country", 4: "the bank letter names another company", 7: "same tax number as another supplier in the batch",
          8: "contact e-mail is on a free-mail domain"}


def state() -> dict:
    p = HOME / "state.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"next": 6001, "requests": {}, "own": []}


def save(s: dict) -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    (HOME / "state.json").write_text(json.dumps(s, indent=1, ensure_ascii=False), encoding="utf-8")


def admin(service: str, path: str, body: dict) -> None:
    token = D.env("harness.env")["SANDBOX_ADMIN_TOKEN"]
    httpx.post(f"{D.url(service)}{path}", json=body, headers={"X-Admin-Token": token}, timeout=120).raise_for_status()


def export(prefix: str) -> dict:
    token = D.env("harness.env")["SANDBOX_ADMIN_TOKEN"]
    r = httpx.get(f"{D.url('crm')}/admin/demo/export", params={"prefix": prefix}, headers={"X-Admin-Token": token}, timeout=120)
    r.raise_for_status()
    return r.json()["demo"]


def api(token: str) -> httpx.Client:
    return httpx.Client(base_url=D.url("api"), headers={"Authorization": f"Bearer {token}"}, timeout=60)


def submitter() -> httpx.Client:
    return api(D.env("harness.env")["API_KEY_TENANT_DEMO"])


def login(username: str, password: str) -> str:
    r = httpx.post(f"{D.url('api')}/v1/auth/login", json={"tenant": "demo", "username": username, "password": password}, timeout=60)
    if r.status_code != 200: sys.exit(f"sign-in refused for {username} ({r.status_code}). Run `setup` first, or check the password.")
    return r.json()["token"]


def approver(simulated: bool) -> httpx.Client:
    if simulated: return api(login("demo-appr", D.env("operator.env")["P5_PASSWORD_DEMO_APPR"]))
    if not sys.stdin.isatty(): sys.exit("a real decision needs a person at a terminal; this is not one")
    return api(login(ACCOUNT, getpass.getpass(f"Password for {ACCOUNT}: ")))


def setup() -> None:
    if not sys.stdin.isatty(): sys.exit("run this yourself in a terminal: it asks you to choose a password")
    admin_token = login("demo-admin", D.env("operator.env")["P5_PASSWORD_DEMO_ADMIN"])
    password = getpass.getpass(f"Choose a password for {ACCOUNT} (at least 12 characters): ")
    if password != getpass.getpass("Again: "): sys.exit("the two entries differ")
    r = api(admin_token).post("/v1/users", json={"username": ACCOUNT, "password": password, "roles": ["approver"]})
    if r.status_code == 409: sys.exit(f"{ACCOUNT} already exists; use the password you chose before")
    if r.status_code != 201: sys.exit(f"account not created ({r.status_code}): {r.text[:200]}")
    print(f"created {ACCOUNT}")


def pdf(line: str) -> str:
    return f"%PDF-1.4\n% {line}\n1 0 obj << /Type /Catalog >> endobj\ntrailer << /Root 1 0 R >>\n%%EOF\n".encode().hex()


def documents(s: dict, bank_name: str) -> list[dict]:
    text = {"registration_certificate": f"SYNTHETIC registration certificate. Company: {s['legal_name']}. Tax number: {s['tax_id']}.",
            "tax_certificate": f"SYNTHETIC tax certificate. Company: {s['legal_name']}. Tax number: {s['tax_id']}.",
            "bank_letter": f"SYNTHETIC bank letter. Account holder: {bank_name}."}
    out = []
    for doc_type, line in text.items():
        spec = {"doc_type": doc_type, "content_hex": pdf(line), "content_type": "application/pdf"}
        out.append(spec)
    return out


def submit_supplier(s: dict, supplier: dict, docs: list[dict], note: str) -> str:
    admin("procurement", "/admin/suppliers/load", {"suppliers": [{"supplier": supplier, "docs": docs}]})
    sid = supplier["supplier_id"]
    r = submitter().post("/v1/executions", json={"workflow_id": "register_supplier", "input": {"supplier_id": sid}, "idempotency_key": f"owner-{sid}-{int(time.time())}"})
    r.raise_for_status()
    shown = []
    for spec in docs:
        row = document_row(sid, spec)
        shown.append({"type": row["doc_type"], "file": row["filename"], "bytes": row["size"], "sha256": row["sha256"],
                      "text": row["content"].decode("latin-1").split("\n")[1].lstrip("% ")})
    s["requests"][sid] = {"execution_id": r.json()["id"], "supplier": supplier, "documents": shown, "note": note}
    return sid


def prepare() -> None:
    s = state()
    first = s["next"]; s["next"] = first + 10
    batch = []
    for i in range(10):
        x = {**synth_supplier(first + i), "tenant": "demo", "approval_status": "approved"}
        x["tax_id"] = f"{x['country']}{300000000 + first * 10 + i}"
        bank = x["legal_name"]
        if i == 2: x["tax_id"] = ("DE" if x["country"] != "DE" else "FR") + x["tax_id"][2:]
        if i == 4: bank = "Northwind Holdings Ltd"
        if i == 7: x["tax_id"], x["country"] = batch[0]["tax_id"], batch[0]["country"]
        if i == 8: x["email"] = x["email"].replace("@example.test", "@freemail.example")
        batch.append(x)
        submit_supplier(s, x, documents(x, bank), BREAKS.get(i, ""))
        save(s)
    print(f"{len(batch)} requests submitted: {batch[0]['supplier_id']} to {batch[-1]['supplier_id']}. Wait half a minute, then run `review`.")
    print("Each request stays open for one hour.\n\n" + RULES)


def show(c: httpx.Client, approval: dict, request: dict) -> None:
    s = request["supplier"]
    print("\n" + "=" * 78 + f"\nREQUEST {s['supplier_id']}: register this supplier in the supplier portal\n" + "=" * 78)
    for label, key in (("Legal name", "legal_name"), ("Trading name", "trading_name"), ("Tax number", "tax_id"), ("Country", "country"),
                       ("Contact", "contact_name"), ("E-mail", "email"), ("Phone", "phone"), ("Address", "address")):
        print(f"  {label:13} {s[key]}")
    print("  Documents:")
    for d in request["documents"]:
        print(f"    - {d['type']} ({d['file']}, {d['bytes']} bytes, fingerprint {d['sha256'][:12]})\n      reads: {d['text']}")
    if (approval.get("payload") or {}).get("display_shortened"): print("  NOTE: at least one value is too long to show in full; approving covers the full value.")
    print(f"  What approving does: {approval['operation']}")
    print(f"  Submitted by {approval['initiator']}; open until {approval['expires_at'][:19]} UTC")


def review(simulated: bool) -> None:
    s = state()
    if not s["requests"]: sys.exit("nothing to review: run `prepare` first")
    c = approver(simulated)
    log = HOME / ("decisions_SIMULATED.jsonl" if simulated else "decisions.jsonl")
    mine = {r["execution_id"]: r for r in s["requests"].values()}
    pending = sorted((a for a in c.get("/v1/approvals", params={"status": "PENDING"}).json() if a["execution_id"] in mine), key=lambda a: a["business_key"])
    if not pending: print("no request of this evaluation is waiting (not ready yet, already decided, or expired)")
    print(RULES)
    for a in pending:
        show(c, a, mine[a["execution_id"]])
        if simulated:
            verb, reason = "approve", "SIMULATED command test; no person looked at this"
        else:
            verb = ""
            while verb not in ("approve", "reject", "skip", "quit"):
                verb = {"a": "approve", "r": "reject", "s": "skip", "q": "quit"}.get(input("  [a]pprove, [r]eject, [s]kip or [q]uit: ").strip().lower()[:1], "")
            if verb == "quit": break
            if verb == "skip": continue
            reason = input("  Reason (one line): ").strip() or "no reason given"
        r = c.post(f"/v1/approvals/{a['id']}/{verb}", json={"reason": reason})
        print(f"  -> {verb}: {'recorded' if r.status_code == 200 else f'refused ({r.status_code}) {r.text[:160]}'}")
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"supplier_id": a["business_key"], "approval_id": a["id"], "decision": verb, "reason": reason, "status_code": r.status_code,
                                 "by": "demo-appr (SIMULATED)" if simulated else ACCOUNT, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}) + "\n")


def ask(prompt: str, default: str, simulated: bool) -> str:
    if simulated: return default
    return input(f"  {prompt} [{default}]: ").strip() or default


def add(kind: str, simulated: bool) -> None:
    if not simulated and not sys.stdin.isatty(): sys.exit("`add` asks you questions; run it yourself in a terminal")
    s = state()
    n = s["next"]; s["next"] = n + 1
    a = lambda p, d: ask(p, d, simulated)  # noqa: E731
    print("Enter your own made-up values (never real personal data). Press Enter to keep the value in brackets.")
    if kind == "supplier":
        base = synth_supplier(n)
        x = {"supplier_id": base["supplier_id"], "tenant": "demo"}
        for key in ("legal_name", "trading_name", "tax_id", "country", "contact_name", "email", "phone", "address"): x[key] = a(key.replace("_", " "), base[key])
        x["approval_status"] = a("approval status in procurement (approved/pending)", "approved")
        sid = submit_supplier(s, x, documents(x, a("account holder named in the bank letter", x["legal_name"])), "your own")
        save(s)
        print(f"{sid} submitted. Run `review` in half a minute to decide it.")
        return
    if kind == "customer":
        ref = f"SRC-{3800 + n % 100}"
        x = {"source_id": ref, "name": a("name", "Owner Test"), "email": a("e-mail", f"owner.{n}@example.test"), "phone": a("phone", "+44 20 7946 0000"), "company": a("company", "Example Trading"),
             "category": a("category (Retail/Wholesale/Enterprise/Government)", "Retail"), "address": a("address", "1 Example Street, Testville"), "approval_status": a("status (approved/pending)", "approved")}
        admin("crm", "/admin/demo/load", {"prefix": "3", "customers": [x], "portal_customers": []})
        workflow, field = "register_customer", "customer_id"
    else:
        ref = f"ORD-{38000 + n % 1000}"
        sku, ordered = a("item code", "SKU-1001"), int(a("quantity ordered", "5"))
        shipped = int(a("quantity the warehouse shipped", str(ordered)))
        x = {"order_id": ref, "status": a("order status (approved/pending)", "approved"), "customer": a("buyer", "Owner Buyer"), "lines": [{"sku": sku, "qty": ordered}],
             "sync_status": "PENDING", "shipment_ref": None, "fulfilled": []}
        admin("crm", "/admin/demo/load", {"prefix": "3", "orders": [x], "shipments": [{"order_id": ref, "shipment_ref": f"SHP-{n:06d}", "status": "Shipped",
                                                                                  "lines": [{"sku": sku, "qty": shipped}], "ack": False}]})
        workflow, field = "sync_fulfillment", "order_id"
    c = submitter()
    r = c.post("/v1/executions", json={"workflow_id": workflow, "input": {field: ref}, "idempotency_key": f"owner-{ref}-{int(time.time())}"}); r.raise_for_status()
    eid, e = r.json()["id"], {}
    for _ in range(180):
        e = c.get(f"/v1/executions/{eid}").json()
        if e["state"] in DONE: break
        time.sleep(1)
    held = export("3")
    rows = held["portal.customers" if kind == "customer" else "oms.orders"].get(ref, [])
    result = {"record": ref, "state": e.get("state"), "why": e.get("error_message"), "written": rows}
    s["own"].append(result); save(s)
    print(f"\n{ref}: {result['state']}{' - ' + result['why'] if result['why'] else ''}")
    print("The portal now holds:" if kind == "customer" else "The order system now holds:", json.dumps(rows, indent=1, ensure_ascii=False) if rows else "nothing")


def decided_in_app(approvals: list[dict], requests: dict, account: str) -> dict:
    """The decisions this account made on this evaluation's requests, as PILOT recorded them (web interface or terminal)."""
    by_execution = {r["execution_id"]: sid for sid, r in requests.items()}
    verbs = {"APPROVED": "approve", "CONSUMED": "approve", "REJECTED": "reject"}
    return {by_execution[a["execution_id"]]: {"decision": verbs[a["status"]], "reason": a["reason"], "status_code": 200}
            for a in approvals if a["execution_id"] in by_execution and a["decided_by_name"] == account and a["status"] in verbs}


def results(simulated: bool) -> None:
    s = state()
    log = HOME / ("decisions_SIMULATED.jsonl" if simulated else "decisions.jsonl")
    decided = {}
    if log.exists():
        for line in log.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row["status_code"] == 200: decided[row["supplier_id"]] = row
    print("SIMULATED test decisions - not a person's" if simulated else "Your decisions")
    held, c = export("6"), submitter()
    wrong = broke = caught = 0
    decided.update(decided_in_app(c.get("/v1/approvals").json(), s["requests"], "demo-appr" if simulated else ACCOUNT))
    for sid, request in sorted(s["requests"].items()):
        e = c.get(f"/v1/executions/{request['execution_id']}").json()
        registered = any(p["status"] == "REGISTERED" for p in held["supplier_portal.profiles"].get(sid, []))
        verdict = decided.get(sid, {}).get("decision", "not decided")
        flag = ""
        if registered and verdict != "approve": flag, wrong = "  <-- REGISTERED WITHOUT AN APPROVAL", wrong + 1
        if request["note"] and request["note"] != "your own" and verdict != "not decided":
            broke += 1; caught += verdict == "reject"
        rule = f"  [broke a house rule: {request['note']}]" if decided.get(sid) and request["note"] not in ("", "your own") else ""
        print(f"  {sid}  {verdict:11}  -> {e['state']:24} portal registered: {'yes' if registered else 'no'}{rule}{flag}")
    for o in s["own"]: print(f"  {o['record']}  your own record -> {o['state']}{' (' + o['why'] + ')' if o['why'] else ''}")
    print(f"\nRegistered without an approval: {wrong} (anything above 0 is a serious failure)")
    if broke: print(f"Requests you decided that broke a house rule: {broke}; you rejected {caught}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["setup", "prepare", "review", "add", "results"])
    ap.add_argument("kind", nargs="?", choices=["supplier", "customer", "order"]); ap.add_argument("--simulated", action="store_true")
    a = ap.parse_args()
    if a.command == "setup": setup()
    elif a.command == "prepare": prepare()
    elif a.command == "review": review(a.simulated)
    elif a.command == "add":
        if not a.kind: sys.exit("add what? supplier, customer or order")
        add(a.kind, a.simulated)
    else: results(a.simulated)


if __name__ == "__main__":
    main()
