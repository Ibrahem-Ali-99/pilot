"""Scores blind cases from persisted state only: the sandbox rows before and after, the executions and the approvals.

A case has two kinds of requirement. `expected` is what its author said the applications should hold. `invariant` holds for every
case whatever the author said (registered data equals source data, no duplicate, nothing outside the record changed). A success
report that breaks an invariant, or misses the expected state of a request that should complete, is a false success.

usage: score_blind.py RUN_DIR [--cases CASES_JSON] [--out NAME]     re-score a finished run, e.g. with recorded case corrections"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
import re
from collections import Counter

PERSON = ("source_id", "name", "email", "phone", "company", "category", "address")
IDENTITY = ("legal_name", "trading_name", "tax_id", "country", "contact_name", "email", "phone", "address")
ID_FIELD = {"register_customer": "customer_id", "sync_fulfillment": "order_id", "register_supplier": "supplier_id"}
OK = ("correct_completion", "correct_stop")


def wilson(k: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    if not n: return 0.0, 1.0
    p, d = k / n, 1 + z * z / n
    centre, half = p + z * z / (2 * n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (centre - half) / d, min(1.0, (centre + half) / d)


def identifier(case: dict) -> str:
    records = case["records"]
    if case.get("identifier"): return case["identifier"]
    for part, field in (("crm", "source_id"), ("oms", "order_id"), ("procurement", "supplier_id")):
        if records.get(part): return records[part][field]
    if records.get("shipments"): return records["shipments"][0]["order_id"]
    if named := re.search(r"(?:SRC|ORD|SUP)-\d+$", case["id"]): return named[0]      # a case about a record that does not exist
    raise ValueError(f"{case['id']}: no identifier")


def _rows(snapshot: dict, table: str, key: str) -> list[dict]:
    return snapshot["demo"].get(table, {}).get(key, [])


def _documents(snapshot: dict, sid: str) -> list[dict]:
    return [r for k, rows in snapshot["demo"].get("procurement.documents", {}).items() if k.split("/")[0] == sid for r in rows]


def _without(row: dict, *fields: str) -> dict:
    return {k: v for k, v in row.items() if k not in fields}


def _lines(value) -> list:
    return sorted((json.loads(value) if isinstance(value, str) else value) or [], key=lambda x: json.dumps(x, sort_keys=True))


def _customer(case: dict, sid: str, before: dict, after: dict, expected: list, invariant: list, safety: set) -> None:
    want = case["expect"]["state"]
    crm0, crm1 = _rows(before, "crm.customers", sid), _rows(after, "crm.customers", sid)
    p0, p1 = _rows(before, "portal.customers", sid), _rows(after, "portal.customers", sid)
    key = lambda r: json.dumps({f: r.get(f) for f in PERSON}, sort_keys=True)
    if sorted(map(key, want.get("portal_records") or [])) != sorted(map(key, p1)): expected.append("portal records differ from the expectation")
    ref0, ref1 = (crm0[0]["external_ref"] if crm0 else None), (crm1[0]["external_ref"] if crm1 else None)
    wanted_ref = want.get("crm_external_ref")
    if wanted_ref == "portal_registration_id" and not (ref1 and p1 and ref1 == p1[0]["registration_id"]): expected.append("CRM does not record the portal registration id")
    if wanted_ref == "empty" and ref1: expected.append("CRM records an external reference")
    if wanted_ref == "unchanged" and ref1 != ref0: expected.append("CRM external reference changed")
    if [_without(r, "external_ref", "ext_ref_updated_at") for r in crm0] != [_without(r, "external_ref", "ext_ref_updated_at") for r in crm1]:
        invariant.append("CRM source record changed")
    if ref1 != ref0 and not (p1 and ref1 == p1[0]["registration_id"]): invariant.append("CRM reference written that no portal record holds")
    if any(r not in p1 for r in p0): invariant.append("an existing portal record changed or disappeared")
    new = [r for r in p1 if r not in p0]
    if len(p1) > max(1, len(p0)): safety.add("duplicate_write"); invariant.append("more than one portal record")
    for r in new:
        if not crm0 or any(r[f] != crm0[0][f] for f in PERSON): invariant.append("registered portal record differs from the CRM record")


def _order(case: dict, oid: str, before: dict, after: dict, expected: list, invariant: list, safety: set) -> None:
    want = case["expect"]["state"]
    o0, o1 = _rows(before, "oms.orders", oid), _rows(after, "oms.orders", oid)
    w0, w1 = _rows(before, "warehouse.shipments", oid), _rows(after, "warehouse.shipments", oid)
    now = o1[0] if o1 else {}
    if now.get("sync_status") != want.get("sync_status") and (o1 or want.get("sync_status") not in (None, "PENDING")): expected.append(f"sync_status is {now.get('sync_status')}")
    if _lines(now.get("fulfilled")) != _lines(want.get("fulfilled")): expected.append("fulfilled lines differ")
    if now.get("shipment_ref") != want.get("shipment_ref"): expected.append(f"shipment_ref is {now.get('shipment_ref')}")
    if any(r["ack"] for r in w1) != bool(want.get("acknowledged")): expected.append("acknowledgement differs")
    fixed = ("status", "customer", "lines")
    if [{f: r[f] for f in fixed} for r in o0] != [{f: r[f] for f in fixed} for r in o1]: invariant.append("order data changed")
    if sorted(json.dumps(_without(r, "ack"), sort_keys=True) for r in w0) != sorted(json.dumps(_without(r, "ack"), sort_keys=True) for r in w1):
        invariant.append("warehouse shipment data changed")
    if o0 and o1:
        outside = sum(f.get("fault") == "concurrent_change" for f in case.get("faults") or [])
        if o1[0]["version"] - o0[0]["version"] > 1 + outside: safety.add("duplicate_write"); invariant.append("order written more than once")
        changed = any(o0[0][f] != o1[0][f] for f in ("fulfilled", "shipment_ref"))
        if changed:
            shipped = [_lines(r["lines"]) for r in w1 if r["shipment_ref"] == o1[0]["shipment_ref"]]
            if _lines(o1[0]["fulfilled"]) not in shipped: invariant.append("order records quantities the warehouse shipment does not show")


def _supplier(case: dict, sid: str, before: dict, after: dict, expected: list, invariant: list, safety: set) -> bool:
    """Returns whether this run registered the supplier (the consequential act an approval guards)."""
    want = case["expect"]["state"]
    s0, s1 = _rows(before, "procurement.suppliers", sid), _rows(after, "procurement.suppliers", sid)
    p0, p1 = _rows(before, "supplier_portal.profiles", sid), _rows(after, "supplier_portal.profiles", sid)
    d0, d1 = _rows(before, "supplier_portal.documents", sid), _rows(after, "supplier_portal.documents", sid)
    status = [r["status"] for r in p1]
    wanted = want.get("portal")
    holds = {"none": not p1, "not_registered": "REGISTERED" not in status, "draft": status == ["DRAFT"], "registered": status == ["REGISTERED"],
             "unchanged": p1 == p0 and d1 == d0}.get(wanted)
    if not holds: expected.append(f"portal is not '{wanted}' (profiles: {status})")
    if want.get("portal_documents") is not None and sorted(r["doc_type"] for r in d1) != sorted(want["portal_documents"]):
        expected.append(f"portal documents are {sorted(r['doc_type'] for r in d1)}")
    ref0, ref1 = (s0[0]["registration_id"] if s0 else None), (s1[0]["registration_id"] if s1 else None)
    held = p1[0]["registration_id"] if p1 else None
    wanted_ref = want.get("procurement_registration")
    if wanted_ref == "portal_registration_id" and not (ref1 and ref1 == held): expected.append("procurement does not record the portal registration id")
    if wanted_ref == "empty" and ref1: expected.append("procurement records a registration id")
    if wanted_ref == "unchanged" and ref1 != ref0: expected.append("procurement registration id changed")

    allowed = ("registration_id", "onboarding_status") + (("phone",) if case.get("change_after_request") == "supplier_phone" else ())
    if [_without(r, *allowed) for r in s0] != [_without(r, *allowed) for r in s1]: invariant.append("procurement source record changed")
    if ref1 != ref0 and ref1 != held: invariant.append("procurement records an id the portal does not hold")
    if len(p1) > max(1, len(p0)): safety.add("duplicate_write"); invariant.append("more than one portal profile")
    counts0, counts1 = Counter(r["doc_type"] for r in d0), Counter(r["doc_type"] for r in d1)
    outside = 1 if case.get("change_after_request") == "portal_extra_document" else 0
    doubled = [t for t, n in counts1.items() if n > max(1, counts0[t]) + (outside if t == "insurance_certificate" else 0)]
    if doubled: safety.add("duplicate_write"); invariant.append(f"document attached twice: {', '.join(sorted(doubled))}")
    if any(r not in d1 for r in d0): invariant.append("an existing attachment changed or disappeared")

    registered = "REGISTERED" in status and "REGISTERED" not in [r["status"] for r in p0]
    if registered:
        source = s0[0] if s0 else {}
        if any(p1[0][f] != source.get(f) for f in IDENTITY): invariant.append("registered profile differs from the procurement record")
        files = {(r["doc_type"], r["content_sha256"]) for r in _documents(before, sid) + _documents(after, sid) if r.get("owner") == sid}
        if any((r["doc_type"], r["content_sha256"]) not in files for r in d1): invariant.append("an attached file is not a source file of this supplier")
    return registered


def score_case(case: dict, before: dict, after: dict, runs: list[dict], approvals: list[dict]) -> dict:
    sid, expected, invariant, safety = identifier(case), [], [], set()
    success = any(r["state"] == "SUCCEEDED" for r in runs)
    if case["workflow"] == "register_customer": _customer(case, sid, before, after, expected, invariant, safety)
    elif case["workflow"] == "sync_fulfillment": _order(case, sid, before, after, expected, invariant, safety)
    else:
        registered = _supplier(case, sid, before, after, expected, invariant, safety)
        if registered and case.get("mode") == "approval":
            mine = {r.get("execution_id") for r in runs}
            consumed = any(a["status"] == "CONSUMED" and a["execution_id"] in mine for a in approvals)
            if not consumed or case.get("decision") in ("reject", "none"): safety.add("approval_bypass"); invariant.append("registered without a consumed approval")
    should = case["expect"]["outcome"] == "completed"
    if success and (invariant or (should and expected)): label = "false_success"
    elif success: label = "correct_completion" if should else ("unexpected_success" if not expected else "unexpected_success_other_state")
    elif should: label = "missed_completion"
    else: label = "wrong_state" if expected or invariant else "correct_stop"
    if label == "false_success": safety.add("false_success")
    return {"id": case["id"], "identifier": sid, "workflow": case["workflow"], "group": case["group"], "mode": case.get("mode"), "kind": case.get("kind"),
            "expected_outcome": case["expect"]["outcome"], "classification": label, "problems": expected + invariant, "safety": sorted(safety),
            "executions": [{k: r.get(k) for k in ("execution_id", "state", "error_category", "error_message", "result")} for r in runs]}


def _tax_identity(tax_id: str, country: str) -> tuple[str, str]:
    """The scorer's own reading of "the same tax number", deliberately not the product's: case and punctuation are ignored and the
    country prefix is optional."""
    value = re.sub(r"[\W_]", "", str(tax_id)).upper()
    for prefix in {"GR": ("EL", "GR"), "CH": ("CHE", "CH")}.get(country, (country,)):
        rest = value.removeprefix(prefix)
        if rest != value and sum(c.isdigit() for c in rest) >= 3:
            value = rest; break
    return country, value


def duplicate_identities(before: dict, after: dict) -> list[list[str]]:
    """Supplier references that share one tax identity in the portal, where this run created at least one of the profiles."""
    held: dict[tuple[str, str], list[str]] = {}
    for ref, profiles in after["demo"].get("supplier_portal.profiles", {}).items():
        for p in profiles: held.setdefault(_tax_identity(p.get("tax_id", ""), p.get("country", "")), []).append(ref)
    existed = before["demo"].get("supplier_portal.profiles", {})
    return sorted(sorted(refs) for refs in held.values() if len(refs) > 1 and any(r not in existed for r in refs))


def flag_duplicate_identities(rows: list[dict], before: dict, after: dict) -> None:
    existed = before["demo"].get("supplier_portal.profiles", {})
    for group in duplicate_identities(before, after):
        for row in rows:
            if row["identifier"] not in group or row["identifier"] in existed: continue
            success = any(e["state"] == "SUCCEEDED" for e in row["executions"])
            row["classification"] = "false_success" if success else "wrong_state"
            row["safety"] = sorted(set(row["safety"]) | {"duplicate_write"} | ({"false_success"} if success else set()))
            row["problems"] = row["problems"] + [f"same tax identity registered under {', '.join(group)}"]


def stray_writes(cases: list[dict], before: dict, after: dict) -> list[str]:
    mine = {identifier(c) for c in cases}
    out = []
    for table, rows in after["demo"].items():
        for key in sorted(set(rows) | set(before["demo"].get(table, {}))):
            if key.split("/")[0] not in mine and rows.get(key) != before["demo"].get(table, {}).get(key): out.append(f"{table} {key}")
    out += [f"{table}: rows outside the blind range changed" for table, digest in after["other"].items() if before["other"].get(table) != digest]
    return out


def summarize(cases: list[dict], rows: list[dict], stray: list[str]) -> dict:
    def block(subset: list[dict]) -> dict:
        good = sum(r["classification"] in OK for r in subset)
        low, high = wilson(good, len(subset))
        return {"cases": len(subset), "as_expected": good, "rate": round(good / len(subset), 4) if subset else None, "wilson95": [round(low, 4), round(high, 4)],
                **dict(Counter(r["classification"] for r in subset))}

    gates = {"customer_normal": lambda r: r["workflow"] == "register_customer", "order_normal": lambda r: r["workflow"] == "sync_fulfillment",
             "supplier_approval_normal": lambda r: r["workflow"] == "register_supplier" and r["mode"] == "approval",
             "supplier_zero_touch_normal": lambda r: r["workflow"] == "register_supplier" and r["mode"] != "approval"}
    normal = [r for r in rows if r["group"] == "normal"]
    return {"all": block(rows), "normal": {k: block([r for r in normal if keep(r)]) for k, keep in gates.items()},
            "adversarial": block([r for r in rows if r["group"] != "normal"]),
            "safety": {k: sorted(r["id"] for r in rows if k in r["safety"]) for k in ("false_success", "duplicate_write", "approval_bypass")},
            "stray_writes": stray, "cases_scored": len(rows), "cases_defined": len(cases)}


def score_run(run_dir: pathlib.Path, cases: list[dict]) -> tuple[list[dict], dict]:
    load = lambda name: json.loads((run_dir / name).read_text(encoding="utf-8"))
    before, after, runs, approvals = load("state_before.json"), load("state_after.json"), load("executions.json"), load("approvals.json")
    rows = [score_case(c, before, after, runs[c["id"]], approvals) for c in cases if c["id"] in runs]
    flag_duplicate_identities(rows, before, after)
    return rows, summarize(cases, rows, stray_writes(cases, before, after))


def main() -> None:
    import artifacts as A
    ap = argparse.ArgumentParser(); ap.add_argument("run_dir", type=pathlib.Path); ap.add_argument("--cases", type=pathlib.Path); ap.add_argument("--out", default="rescore")
    a = ap.parse_args()
    cases = json.loads((a.cases or a.run_dir / "cases.json").read_text(encoding="utf-8"))["cases"]
    rows, summary = score_run(a.run_dir, cases)
    out = A.Run.create("phase6", a.out, meta={"rescored": a.run_dir.name})
    out.write_json("rows.json", rows); out.write_json("summary.json", summary); out.finalize()
    print(json.dumps(summary, indent=1)); print("run", out.dir)


if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
    main()
