"""Fills the separate showcase installation (project pilot_show) with fictional companies and real PILOT runs.

  python scripts/pilot_install.py --project pilot_show --port-base 47400 --net 10.248
  python scripts/showcase.py                       once, on the fresh installation; takes about two hours
  python scripts/showcase.py --resume [MINUTES]    carries on if the fill was interrupted, optionally over fewer minutes
  python scripts/showcase.py approvals             three fresh requests that wait for a decision

Every run is a real one: submitted through the public API by the operator's account at the time it happens, and decided
by the approver's account a few minutes later. Nothing is backdated or written by hand. The record numbers are those of
scripts/pilot_demo.py, so the New run page works; SRC-7001, ORD-70001 and SUP-7001 are left unused for a live run.
Refuses to touch any other installation."""
from __future__ import annotations

import os

os.environ["PILOT_PROJECT"] = "pilot_show"                  # before pilot_deploy reads it

import ctypes  # noqa: E402
import random  # noqa: E402
import sys  # noqa: E402
import time  # noqa: E402

import httpx  # noqa: E402

import pilot_demo as demo  # noqa: E402
import pilot_deploy as D  # noqa: E402
from showcase_documents import Renderer  # noqa: E402

APPROVE = {f"SUP-{n}" for n in range(7002, 7012)}
REJECT = {"SUP-7012"}
LAST_THREE = ["SUP-7013", "SUP-7014", "SUP-7015"]                    # submitted near the end and left waiting
SPAN_S = 115 * 60
DECIDE_AFTER_S = (45, 330)                                           # how long a request sits before the approver answers
MIN_FREE_BYTES = 2 * 1024 ** 3

FIRST = ["Nadia", "Tomas", "Priya", "Marcus", "Leila", "Jonas", "Amira", "Felix", "Ines", "Daniel", "Sofia", "Karim", "Elena", "Victor", "Maya", "Hugo"]
LAST = ["Haddad", "Lindqvist", "Raman", "Okafor", "Moreau", "Brandt", "Salem", "Novak", "Duarte", "Whitfield", "Petrova", "Aziz"]
PLACES = ["Alder", "Northgate", "Riverside", "Ashford", "Bellwater", "Copperfield", "Eastbrook", "Fairview", "Glenmoor", "Highfield", "Ironbridge", "Kingsway",
          "Larkspur", "Maplewood", "Norwood", "Oakridge", "Pinecrest", "Quarry Lane", "Redstone", "Stonebridge", "Thornbury", "Westerly", "Willowmere", "Brightwater",
          "Clearwell", "Dunmore", "Elmstead", "Foxglove", "Greyfield", "Hollins"]
TRADES = ["Foods", "Logistics", "Interiors", "Medical Supplies", "Electrical", "Print Works", "Hardware", "Hospitality", "Garden Centre", "Engineering"]
SUPPLY = ["Packaging", "Freight", "Components", "Textiles", "Provisions", "Instruments", "Coatings", "Office Supply", "Timber", "Catering"]
STREETS = ["Station Road", "Mill Street", "Canal Wharf", "Market Square", "Foundry Way", "Orchard Avenue", "Kiln Lane", "Bridge Street"]
TOWNS = ["Bristol", "Leeds", "Norwich", "Exeter", "York", "Lincoln", "Chester", "Durham"]


def person(n: int) -> str:
    return f"{FIRST[n % len(FIRST)]} {LAST[(n * 5) % len(LAST)]}"


def address(n: int) -> str:
    return f"{3 + (n * 7) % 180} {STREETS[n % len(STREETS)]}, {TOWNS[(n * 3) % len(TOWNS)]}"


def mail(name: str, company: str) -> str:
    return f"{name.replace(' ', '.')}@{''.join(company.split()[:2]).replace('&', '')}.example".lower()


def records(renderer: Renderer) -> dict:
    """The demonstration records and what each is for, with every name, address and document rewritten."""
    from supplier_data import DOC_TYPES
    r = demo.records()
    by_id: dict[str, dict] = {}
    for i, c in enumerate(r["customers"]):
        company = f"{PLACES[i % len(PLACES)]} {TRADES[(i * 3) % len(TRADES)]}"
        name = person(i)
        by_id[c["source_id"]] = {"name": name, "company": company, "email": mail(name, company), "phone": f"+44 20 7946 {100 + i * 13:04d}", "address": address(i)}
    for c in r["customers"]: c.update(by_id[c["source_id"]])
    for c in r["portal_customers"]:
        suffix = " JR" if c["name"].endswith(" JR") else ""
        c.update(by_id[c["source_id"]]); c["name"] += suffix
    for i, order in enumerate(r["orders"]):
        order["customer"] = f"{PLACES[(i * 7) % len(PLACES)]} {TRADES[i % len(TRADES)]}"
    people: dict[str, dict] = {}
    for i, item in enumerate(r["suppliers"]):
        s = item["supplier"]
        trading = f"{PLACES[(i * 11 + 4) % len(PLACES)]} {SUPPLY[i % len(SUPPLY)]}"
        contact = person(i + 9)
        people[s["supplier_id"]] = {"trading_name": trading, "legal_name": f"{trading} Ltd", "contact_name": contact, "email": mail(contact, trading),
                                    "phone": f"+44 161 496 {200 + i * 17:04d}", "address": address(i + 40), "country": "GB", "tax_id": f"GB{284915000 + i * 137}"}
        s.update(people[s["supplier_id"]])
        for spec in item["docs"]:
            kind = DOC_TYPES[spec["doc_type"]]
            spec.update(content_type=kind, content_hex=renderer.document(s, spec["doc_type"], kind).hex())
    for p in r["profiles"]:
        other = p["fields"]["legal_name"] == "Somebody Else Ltd"                 # the identity conflict: another company holds the tax number
        p["fields"].update(people[p["supplier_ref"]])
        if other: p["fields"].update(legal_name="Harlow & Finch Ltd", trading_name="Harlow & Finch")
        for spec in p["docs"]:
            if "content_hex" not in spec:                                        # an older attachment that differs from the source's
                kind = DOC_TYPES[spec["doc_type"]]
                spec.update(content_type=kind, content_hex=renderer.document(p["fields"], spec["doc_type"], kind, "Superseded issue.").hex())
    return r


def load(r: dict) -> None:
    demo.admin("crm", "/admin/demo/load", {k: r[k] for k in ("customers", "portal_customers", "orders", "shipments")})
    demo.admin("procurement", "/admin/suppliers/purge", {"demo": True})
    demo.admin("procurement", "/admin/suppliers/load", {"suppliers": r["suppliers"], "profiles": r["profiles"]})


def signed_in(username: str, password: str) -> httpx.Client:
    r = httpx.post(f"{D.url('api')}/v1/auth/login", json={"tenant": "demo", "username": username, "password": password}, timeout=60)
    r.raise_for_status()
    # The server closes an idle connection after five seconds, which is also how often the fill asks: drop it sooner.
    return httpx.Client(base_url=D.url("api"), headers={"Authorization": f"Bearer {r.json()['token']}"}, timeout=60, limits=httpx.Limits(keepalive_expiry=2))


def accounts() -> dict[str, httpx.Client]:
    """Signs in as the operator and the approver the installation created (scripts/p5_setup.py)."""
    op = D.env("operator.env")
    admin = signed_in("demo-admin", op["P5_PASSWORD_DEMO_ADMIN"])
    # A request left for the recording must not expire the same hour: a day is the longest allowed.
    policy = next(p for p in admin.get("/v1/approval-policies").json() if p["name"] == "supplier-finalization")
    body = {"name": policy["name"], "workflow_id": policy["workflow_id"], "step_id": policy["step_id"], "enabled": True, "rule": {**policy["rule"], "ttl_s": 24 * 3600}}
    r = admin.put(f"/v1/approval-policies/{policy['name']}", json=body)
    if r.status_code != 200: print(f"note: approval time limit left at one hour ({r.status_code})")
    return {name: signed_in(name, op[f"PILOT_PASSWORD_{name.upper()}"]) for name in ("operator", "approver")}


def submit(c: httpx.Client, scenario: dict, key: str) -> str:
    r = c.post("/v1/executions", json={"workflow_id": scenario["workflow"], "input": scenario["input"], "idempotency_key": f"run-{key}"})
    r.raise_for_status()
    return r.json()["id"]


def free_bytes() -> int:
    """Physical memory the host can still give out (Windows); elsewhere the check is skipped."""
    if os.name != "nt": return MIN_FREE_BYTES
    class Status(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), *((n, ctypes.c_ulonglong) for n in ("total", "free", "tp", "fp", "tv", "fv", "ev"))]
    status = Status(length=ctypes.sizeof(Status))
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    return status.free


def schedule() -> list[tuple[float, str]]:
    """(seconds after the start, record): mixed workflows, uneven gaps as in a working day, the waiting three at the end."""
    keys = [f"SRC-{n}" for n in (*range(7002, 7020), 7025, 7027, 7029)]
    keys += [f"ORD-{n}" for n in (*range(70002, 70016), 70023, 70024, 70025, 70029, 70033, 70037, 70039)]
    keys += [f"SUP-{n}" for n in (*range(7002, 7013), 7023, 7027, 7029)]
    rng = random.Random(21)
    rng.shuffle(keys)
    step = SPAN_S / (len(keys) + len(LAST_THREE))
    times = [max(0.0, i * step + rng.uniform(-0.45, 0.45) * step) for i in range(len(keys))]
    plan = list(zip(times, keys, strict=True))
    plan += [(SPAN_S - 9 * 60 + 4 * 60 * i + rng.uniform(0, 60), key) for i, key in enumerate(LAST_THREE)]
    return sorted(plan)


def fill(people: dict[str, httpx.Client], scenarios: dict, minutes: float | None = None) -> None:
    op, approver = people["operator"], people["approver"]
    done = {run["business_key"] for offset in (0, 100) for run in op.get("/v1/history", params={"limit": 100, "offset": offset}).json()["items"]}
    queue = [(at, key) for at, key in schedule() if key not in done]
    shift = queue[0][0] if queue else 0
    scale = min(1.0, minutes * 60 / (queue[-1][0] - shift)) if minutes and len(queue) > 1 else 1.0
    queue = [((at - shift) * scale, key) for at, key in queue]
    start, due = time.time(), {}
    print(f"{len(queue)} runs to submit", flush=True)
    while True:
        try:
            now = time.time()
            if queue and now - start >= queue[0][0]:
                if free_bytes() < MIN_FREE_BYTES:
                    print(time.strftime("%H:%M:%S"), "waiting: less than 2 GB of memory is free", flush=True)
                    time.sleep(30)
                    continue
                key = queue[0][1]
                submit(op, scenarios[key], key)
                queue.pop(0)
                print(time.strftime("%H:%M:%S"), "submitted", key, f"({len(queue)} left)", flush=True)
            waiting = approver.get("/v1/inbox/approvals", params={"status": "PENDING", "limit": 100}).json()["items"]
            for a in waiting:
                key = a["business_key"]
                if key not in APPROVE | REJECT or now < due.setdefault(a["id"], now + random.uniform(*DECIDE_AFTER_S)): continue
                verb, reason = ("approve", "Documents match the supplier's details.") if key in APPROVE else ("reject", "Please send a current bank letter first.")
                r = approver.post(f"/v1/approvals/{a['id']}/{verb}", json={"reason": reason})
                if r.status_code != 409: r.raise_for_status()
                print(time.strftime("%H:%M:%S"), verb, key, flush=True)
            if not queue and not any(a["business_key"] in APPROVE | REJECT for a in waiting):
                runs = op.get("/v1/history", params={"limit": 100}).json()["items"]
                if all(run["state"] in demo.TERMINAL | {"AWAITING_APPROVAL"} for run in runs):
                    states: dict[str, int] = {}
                    for run in runs: states[run["state"]] = states.get(run["state"], 0) + 1
                    print("runs:", len(runs), states, flush=True)
                    return
        except httpx.HTTPError as problem:                           # the API may be restarting; submissions carry a key, so repeating is safe
            print(time.strftime("%H:%M:%S"), "retrying after", type(problem).__name__, flush=True)
            if isinstance(problem, httpx.HTTPStatusError) and problem.response.status_code == 401:
                people = accounts(); op, approver = people["operator"], people["approver"]
            time.sleep(10)
        time.sleep(5)


def fresh_approvals(count: int = 3) -> None:
    """New suppliers, so that the requests are new however often this is run."""
    people = accounts()
    op = people["operator"]
    seen = {run["business_key"] for offset in range(0, 1000, 100) for run in op.get("/v1/history", params={"limit": 100, "offset": offset}).json()["items"]}
    first = max([7100] + [int(k[4:]) for k in seen if k.startswith("SUP-")]) + 1
    from supplier_data import DOC_TYPES
    suppliers = []
    with Renderer() as renderer:
        for n in range(first, first + count):
            trading = f"{PLACES[n * 11 % len(PLACES)]} {SUPPLY[n * 3 % len(SUPPLY)]}"
            contact = person(n)
            s = {"supplier_id": f"SUP-{n}", "tenant": "demo", "approval_status": "approved", "trading_name": trading, "legal_name": f"{trading} Ltd", "contact_name": contact,
                 "email": mail(contact, trading), "phone": f"+44 161 496 {n % 10000:04d}", "address": address(n), "country": "GB", "tax_id": f"GB{285000000 + n * 137}"}
            docs = [{"doc_type": t, "content_type": DOC_TYPES[t], "content_hex": renderer.document(s, t, DOC_TYPES[t]).hex()}
                    for t in ("registration_certificate", "tax_certificate", "bank_letter")]
            suppliers.append({"supplier": s, "docs": docs})
    demo.admin("procurement", "/admin/suppliers/load", {"suppliers": suppliers, "profiles": []})
    ids = {item["supplier"]["supplier_id"]: submit(op, {"workflow": "register_supplier", "input": {"supplier_id": item["supplier"]["supplier_id"]}}, item["supplier"]["supplier_id"])
           for item in suppliers}
    end = time.time() + 600
    for key, eid in ids.items():
        while (state := op.get(f"/v1/executions/{eid}").json()["state"]) not in demo.TERMINAL | {"AWAITING_APPROVAL"}:
            if time.time() > end: sys.exit(f"{key} is still running after 10 minutes")
            time.sleep(2)
        print(key, "->", "waiting for approval" if state == "AWAITING_APPROVAL" else state, flush=True)


def main() -> None:
    if D.PROJECT != "pilot_show": sys.exit("this only fills the showcase installation")
    if sys.argv[1:] == ["approvals"]: return fresh_approvals()
    args = sys.argv[1:]
    if args and (args[0] != "--resume" or len(args) > 2 or (len(args) == 2 and not args[1].isdigit())):
        sys.exit("usage: showcase.py [--resume [MINUTES] | approvals]")
    resume, minutes = bool(args), int(args[1]) if len(args) == 2 else None
    people = accounts()
    if not resume and people["operator"].get("/v1/history", params={"limit": 1}).json()["total"]:
        sys.exit("the showcase already has history; --resume carries on, or remove the pilot_show installation to start again")
    with Renderer() as renderer:
        r = records(renderer)
    if not resume: load(r)
    fill(people, r["scenarios"], minutes)


if __name__ == "__main__":
    main()
