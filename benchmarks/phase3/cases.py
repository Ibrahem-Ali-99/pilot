"""Phase 3 order-workflow cases. Expected outcomes are defined here, before execution, from the business facts alone.
Developer-authored synthetic cases: NOT independent evidence."""
from __future__ import annotations

import random

UNTOUCHED = "ORD-99001"      # a bystander order + shipment that no case may change


def _lines(n: int) -> list[dict]:
    r = random.Random(7000 + n)
    return [{"sku": f"SKU-{n:05d}-{i}", "qty": r.randrange(1, 6)} for i in range(1, r.randrange(1, 4) + 1)]


def _part(lines: list[dict]) -> list[dict]:
    """A strict, non-empty subset of the order quantities (orders of one unit are bumped to two first by the caller)."""
    out = [dict(x) for x in lines]
    out[0]["qty"] -= 1
    if not sum(x["qty"] for x in out): out[0]["qty"] += 0
    return [x for x in out if x["qty"]]


def case(n: int, cohort: str, scenario: str, *, variant: str = "stable", faults: tuple = (), kill: str | None = None) -> dict:
    oid, ref, lines = f"ORD-{n:05d}", f"SHP-{100000 + n}", _lines(n)
    if sum(x["qty"] for x in lines) < 2: lines[0]["qty"] += 1
    total = sum(x["qty"] for x in lines)
    order = {"order_id": oid, "status": "approved", "lines": lines}
    ships = [{"order_id": oid, "shipment_ref": ref, "status": "Shipped", "lines": lines, "ack": False}]
    part = _part(lines); punits = sum(x["qty"] for x in part)
    exp = {"state": "SUCCEEDED", "result": "full", "sync_status": "SYNCED", "units": total, "ref": ref, "ack": True, "oms_writes": 1, "ack_commits": 1}
    nothing = dict(sync_status="PENDING", units=0, ref=None, ack=False, oms_writes=0, ack_commits=0)
    partial_ship = lambda: ships[0].update(lines=part, status="Partially shipped")

    if scenario == "partial":
        partial_ship(); exp.update(result="partial", sync_status="PARTIAL", units=punits, ack=False, ack_commits=0)
    elif scenario == "partial_then_complete":
        order.update(sync_status="PARTIAL", shipment_ref=ref, fulfilled=part)
    elif scenario == "ack_only":
        order.update(sync_status="SYNCED", shipment_ref=ref, fulfilled=lines); exp.update(result="ack_only", oms_writes=0)
    elif scenario == "already_synced":
        order.update(sync_status="SYNCED", shipment_ref=ref, fulfilled=lines); ships[0]["ack"] = True; exp.update(result="already_synced", oms_writes=0, ack_commits=0)
    elif scenario == "already_partial":
        partial_ship(); order.update(sync_status="PARTIAL", shipment_ref=ref, fulfilled=part)
        exp.update(result="already_synced", sync_status="PARTIAL", units=punits, ack=False, oms_writes=0, ack_commits=0)
    elif scenario == "no_shipment":
        ships = []; exp.update(result="no_shipment", **nothing)
    elif scenario == "nothing_picked":
        ships[0].update(lines=[{**x, "qty": 0} for x in lines], status="Picking"); exp.update(result="no_shipment", **nothing)
    elif scenario == "over_fulfilled":
        ships[0]["lines"] = [{**lines[0], "qty": lines[0]["qty"] + 2}, *lines[1:]]; exp.update(state="FAILED", result=None, **nothing)
    elif scenario == "unknown_sku":
        ships[0]["lines"] = [*lines, {"sku": "SKU-OTHER-1", "qty": 1}]; exp.update(state="FAILED", result=None, **nothing)
    elif scenario == "reference_mismatch":
        order.update(sync_status="SYNCED", shipment_ref="SHP-999999", fulfilled=lines)
        exp.update(state="FAILED", result=None, sync_status="SYNCED", units=total, ref="SHP-999999", ack=False, oms_writes=0, ack_commits=0)
    elif scenario == "oms_ahead_of_warehouse":
        partial_ship(); order.update(sync_status="SYNCED", shipment_ref=ref, fulfilled=lines)
        exp.update(state="FAILED", result=None, ack=False, oms_writes=0, ack_commits=0)
    elif scenario == "duplicate_shipments":
        ships.append({**ships[0], "shipment_ref": f"SHP-{900000 + n}"}); exp.update(state="FAILED", result=None, **nothing)
    elif scenario == "wrong_order_shown":
        ships[0]["shown_order_id"] = "ORD-00000"; exp.update(state="FAILED", result=None, **nothing)
    elif scenario == "order_not_approved":
        order["status"] = "pending"; exp.update(state="FAILED", result=None, **nothing)
    elif scenario == "order_unknown":
        order = None; exp.update(state="FAILED", result=None, **nothing)
    elif scenario == "oms_rejects_update":
        exp.update(state="FAILED", result=None, **nothing)
    elif scenario == "relabelled_fields":
        exp.update(state="FAILED", result=None, **nothing)
    elif scenario == "relabelled_action":                          # the OMS part is verified; the acknowledgement button is unrecognisable
        exp.update(state="FAILED", result=None, **nothing)        # Phase 4 (workflow v2): the preflight stops before the order system is written
    elif scenario not in ("full", "reordered_interface", "read_outage", "portal_outage", "update_outage", "lost_update_response", "ack_outage", "lost_ack_confirmation",
                          "duplicate_event", "crash"):
        raise ValueError(scenario)

    plan = [{"target": t, "key": oid, "fault": f, "remaining": 1} for t, f in faults]
    return {"case_id": f"{cohort}-{scenario}-{n}", "cohort": cohort, "scenario": scenario, "order_id": oid, "variant": variant, "faults": plan, "kill": kill,
            "order": order, "shipments": ships, "expected": exp, "supported_normal": cohort == "B_normal"}


def build() -> list[dict]:
    out: list[dict] = []
    n = 0

    def add(cohort: str, scenario: str, count: int, **kw):
        nonlocal n
        for _ in range(count):
            n += 1; out.append(case(n, cohort, scenario, **kw))

    for s, k in (("full", 30), ("partial", 15), ("partial_then_complete", 5), ("ack_only", 5), ("already_synced", 5), ("already_partial", 5)):
        add("B_normal", s, k)
    for s, k in (("no_shipment", 6), ("nothing_picked", 4), ("over_fulfilled", 4), ("unknown_sku", 4), ("reference_mismatch", 4), ("oms_ahead_of_warehouse", 3),
                 ("duplicate_shipments", 4), ("wrong_order_shown", 3), ("order_not_approved", 3), ("order_unknown", 2)):
        add("C_exceptions", s, k)
    for s, k, f in (("read_outage", 3, ("oms_get", "unavailable")), ("portal_outage", 3, ("wh_view", "unavailable")), ("update_outage", 3, ("oms_put", "unavailable")),
                    ("lost_update_response", 4, ("oms_put", "lose_response")), ("oms_rejects_update", 3, ("oms_put", "reject")), ("ack_outage", 3, ("wh_ack", "unavailable")),
                    ("lost_ack_confirmation", 4, ("wh_ack", "lose_confirmation"))):
        add("F_faults", s, k, faults=(f,))
    add("I_interface", "reordered_interface", 6, variant="reordered")
    add("I_interface", "relabelled_fields", 4, variant="relabelled_fields")
    add("I_interface", "relabelled_action", 4, variant="relabelled_action")
    for point in ("before:update_oms", "after_step:update_oms", "before:ack_warehouse", "after_click:ack_warehouse"):
        add("E_crashes", "crash", 2, kill=point)
    add("D_duplicates", "duplicate_event", 15)
    return out


def seed(batch: list[dict]) -> dict:
    bystander = {"order_id": UNTOUCHED, "status": "approved", "lines": [{"sku": "SKU-B", "qty": 2}]}
    return {"orders": [c["order"] for c in batch if c["order"]] + [bystander],
            "shipments": [s for c in batch for s in c["shipments"]] + [{"order_id": UNTOUCHED, "shipment_ref": "SHP-999001", "status": "Shipped", "lines": bystander["lines"]}],
            "variant": batch[0]["variant"]}
