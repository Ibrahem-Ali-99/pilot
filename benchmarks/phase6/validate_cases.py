"""Checks the FORMAT of a blind case file, never whether an expectation is right. usage: validate_cases.py CASES_JSON [--no-counts]"""
from __future__ import annotations

import json
import pathlib
import re
import sys
from collections import Counter

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "benchmarks/phase6"), str(ROOT / "sandbox/common")]
import score_blind as S  # noqa: E402
from supplier_data import document_row  # noqa: E402

IDS = {"register_customer": r"SRC-3\d{3}", "sync_fulfillment": r"ORD-3\d{4}", "register_supplier": r"SUP-3\d{3}"}
FAULTS = {"crm_put": {"unavailable", "lose_response"}, "portal_register": {"unavailable", "lose_confirmation"}, "oms_get": {"unavailable"},
          "oms_put": {"unavailable", "reject", "lose_response", "concurrent_change"}, "wh_view": {"unavailable"}, "wh_ack": {"unavailable", "lose_confirmation"},
          "sup_search": {"unavailable"}, "sup_upload": {"fail", "truncate", "lose_response"}, "sup_finalize": {"unavailable", "lose_response"},
          "proc_put": {"unavailable", "lose_response"}, "proc_doc": {"alter_after_first"}, "sup_ui": {"no_checksum", "relabel_field", "relabel_action"}}
WRITES = {"register_customer": {"register", "update_crm"}, "sync_fulfillment": {"update_oms", "ack_warehouse"},
          "register_supplier": {"create_profile", "save_contact", "upload_documents", "finalize", "set_registration"}}
CHANGES = {None, "supplier_phone", "document_new_version", "portal_extra_document"}
PERSON = ("source_id", "name", "email", "phone", "company", "category", "address")
STATE_KEYS = {"register_customer": {"portal_records", "crm_external_ref"}, "sync_fulfillment": {"sync_status", "fulfilled", "shipment_ref", "acknowledged"},
              "register_supplier": {"portal", "portal_documents", "procurement_registration"}}
MINIMUM = {"customer_normal": 200, "order_normal": 100, "supplier_approval_normal": 100, "supplier_zero_touch_normal": 100, "adversarial": 100}


def bucket(c: dict) -> str:
    if c["group"] != "normal": return "adversarial"
    if c["workflow"] == "register_customer": return "customer_normal"
    if c["workflow"] == "sync_fulfillment": return "order_normal"
    return "supplier_approval_normal" if c.get("mode") == "approval" else "supplier_zero_touch_normal"


def problems(cases: list[dict], counts: bool = True) -> list[str]:
    out: list[str] = []
    seen_ids: Counter = Counter()
    seen_records: Counter = Counter()
    portal_emails: Counter = Counter()
    for n, c in enumerate(cases):
        who = str(c.get("id", f"#{n}"))
        try:
            wf, records, expect = c["workflow"], c["records"], c["expect"]
            seen_ids[c["id"]] += 1
            sid = S.identifier(c); seen_records[sid] += 1
            if not re.fullmatch(IDS[wf], sid): out.append(f"{who}: identifier {sid} outside the reserved range")
            if c["group"] not in ("normal", "adversarial"): out.append(f"{who}: group")
            if c.get("mode") not in (("approval", "zero_touch") if wf == "register_supplier" else ("zero_touch", None)): out.append(f"{who}: mode")
            if c.get("mode") == "approval" and c.get("decision") not in ("approve", "reject", "none"): out.append(f"{who}: decision")
            if c.get("change_after_request") not in CHANGES: out.append(f"{who}: change_after_request")
            if c.get("submissions", 1) not in (1, 2, 3): out.append(f"{who}: submissions")
            if expect["outcome"] not in ("completed", "stopped"): out.append(f"{who}: outcome")
            if set(expect["state"]) != STATE_KEYS[wf]: out.append(f"{who}: expected state keys {sorted(expect['state'])}")
            for f in c.get("faults") or []:
                if f["fault"] not in FAULTS.get(f["target"], set()): out.append(f"{who}: unknown fault {f['target']}/{f['fault']}")
                if f["key"].split(":")[0] != sid: out.append(f"{who}: fault key {f['key']} is not this case's record")
            if kill := c.get("kill_worker"):
                if kill["when"] not in ("before", "after") or kill["write"] not in WRITES[wf]: out.append(f"{who}: kill_worker")
            if wf == "register_customer":
                for r in ([records["crm"]] if records.get("crm") else []) + records.get("portal_existing", []):
                    if missing := [f for f in PERSON if f not in r]: out.append(f"{who}: record lacks {missing}")
                    if not re.fullmatch(IDS[wf], r["source_id"]): out.append(f"{who}: record id {r['source_id']}")
                for r in records.get("portal_existing", []): portal_emails[r["email"].lower()] += 1
            elif wf == "sync_fulfillment":
                if records.get("oms"): json.dumps(records["oms"]["lines"])
                for s in records.get("shipments", []):
                    if s["order_id"] != sid or not {"shipment_ref", "status", "lines", "ack"} <= set(s): out.append(f"{who}: shipment record")
            else:
                for spec in records.get("documents", []) + ((records.get("portal_existing") or {}).get("documents") or []):
                    document_row(spec.get("owner") or sid, spec)
        except Exception as e:                       # any malformed case is reported by name, not fatal for the others
            out.append(f"{who}: unreadable ({type(e).__name__}: {e})")
    out += [f"duplicate case id {k}" for k, v in seen_ids.items() if v > 1]
    out += [f"record identifier {k} used by {v} cases" for k, v in seen_records.items() if v > 1]
    out += [f"portal e-mail {k} preloaded {v} times" for k, v in portal_emails.items() if v > 1]
    if counts:
        have = Counter(bucket(c) for c in cases if "group" in c and "workflow" in c)
        out += [f"only {have[k]} {k} cases (minimum {v})" for k, v in MINIMUM.items() if have[k] < v]
    return out


if __name__ == "__main__":
    data = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))["cases"]
    found = problems(data, counts="--no-counts" not in sys.argv)
    print(len(data), "cases;", dict(Counter(bucket(c) for c in data)))
    print("\n".join(found[:60]) or "format ok", f"\n({len(found)} problems)" if found else "")
    sys.exit(1 if found else 0)
