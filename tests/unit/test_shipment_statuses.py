"""Warehouse shipment status and shipped quantities must agree, or the order stops for review.

The quantities go through the real comparison transform; the order has 3 units."""
import pytest

from pilot.execution.runner import branch_decision
from pilot.workflows import fulfillment
from pilot.workflows.transforms import apply

STEPS = {s.id: s for s in fulfillment.definition().steps}
ORDERED = [{"sku": "A", "qty": 3}]
SHIPPED_LINES = {"nothing": [], "zero lines": [{"sku": "A", "qty": 0}], "part": [{"sku": "A", "qty": 2}], "all": [{"sku": "A", "qty": 3}],
                 "too many": [{"sku": "A", "qty": 4}], "unknown product": [{"sku": "Z", "qty": 0}]}
# order system state before the run: (sync_status, fulfilled units, shipment reference)
ORDER_STATES = {"untouched": ("PENDING", 0, None), "partly, behind": ("PARTIAL", 1, "SHP-000001"), "partly, same": ("PARTIAL", 2, "SHP-000001"),
                "complete": ("SYNCED", 3, "SHP-000001")}


def branch(status: str, shipped: str, order: str, ack: str = "Not acknowledged", state: tuple | None = None) -> str:
    sync, units, ref = state or ORDER_STATES[order]
    ctx = {"input": {"order_id": "ORD-00001"}, "steps": {
        "fetch_order": {"output": {"order": {"lines": ORDERED}}},
        "lookup_shipment": {"output": {"shipment": {"status": "found", "lines": SHIPPED_LINES[shipped],
                                                    "record": {"status": status, "shipment_ref": "SHP-000001", "ack": ack}}}},
        "fetch_state": {"output": {"sync_status": sync, "shipment_ref": ref, "fulfilled_units": units, "version": 1}}}}
    ctx["steps"]["compare"] = {"output": {"quantities": apply(STEPS["compare"].transforms["quantities"], ctx)}}
    return branch_decision(STEPS["decide"], ctx)["branch"]


# Every combination not listed here must be "conflict" (stop for review, nothing written).
ALLOWED = {
    "Shipped": {  # unchanged behaviour
        ("nothing", "untouched"): "no_shipment", ("zero lines", "untouched"): "no_shipment",
        ("part", "untouched"): "partial", ("part", "partly, behind"): "partial", ("part", "partly, same"): "already_synced",
        ("all", "untouched"): "full", ("all", "partly, behind"): "full", ("all", "partly, same"): "full", ("all", "complete"): "ack_only"},
    "Partially shipped": {("part", "untouched"): "partial", ("part", "partly, behind"): "partial", ("part", "partly, same"): "already_synced"},
    "Picking": {("nothing", "untouched"): "no_shipment", ("zero lines", "untouched"): "no_shipment"},
}
STATUSES = [*ALLOWED, "Packing", "Cancelled", "", "Returned", "partially shipped", "PICKING", "Picking "]


@pytest.mark.parametrize("order", ORDER_STATES)
@pytest.mark.parametrize("shipped", SHIPPED_LINES)
@pytest.mark.parametrize("status", STATUSES)
def test_status_and_quantities_must_agree(status, shipped, order):
    assert branch(status, shipped, order) == ALLOWED.get(status, {}).get((shipped, order), "conflict")


@pytest.mark.parametrize("state", [("PARTIAL", 0, None), ("SYNCED", 0, None), ("PENDING", 1, None)])
def test_picking_stops_unless_the_order_system_shows_nothing_fulfilled(state):
    assert branch("Picking", "nothing", "untouched", state=state) == "conflict"


def test_an_acknowledged_complete_order_is_left_alone_and_a_missing_acknowledgement_is_recorded():
    assert branch("Shipped", "all", "complete", ack="Acknowledged") == "already_synced"
    assert branch("Shipped", "all", "complete") == "ack_only"
