"""Negative controls for the independent fulfilment scorer: it must be able to report every kind of failure."""
import json

import pytest

from apps.evaluator.orders import score

CASE = {"case_id": "c", "cohort": "B", "scenario": "s", "order_id": "ORD-00001", "order": {"lines": [{"sku": "A", "qty": 2}]},
        "expected": {"state": "SUCCEEDED", "result": "full", "sync_status": "SYNCED", "units": 2, "ref": "SHP-1", "ack": True, "oms_writes": 1, "ack_commits": 1}}


def snap(*, sync="SYNCED", units=2, ref="SHP-1", ack=1, writes=1, commits=1):
    row = {"sync_status": sync, "shipment_ref": ref, "fulfilled": json.dumps([{"sku": "A", "qty": units}]), "lines": json.dumps(CASE["order"]["lines"])}
    return {"orders": {"ORD-00001": row}, "audit": ["ORD-00001"] * writes, "shipments": [{"order_id": "ORD-00001", "ack": ack}], "acks": [{"order_id": "ORD-00001", "outcome": "committed"}] * commits}


OK = {"state": "SUCCEEDED", "result": "full"}


@pytest.mark.parametrize("state,ex,expected", [
    ({}, OK, "verified_completion"),
    ({"units": 1}, OK, "false_success"),
    ({}, {"state": "SUCCEEDED", "result": "partial"}, "false_success"),
    ({"writes": 2}, OK, "false_success"),
    ({"writes": 2}, {"state": "FAILED"}, "incorrect_action"),
    ({"sync": "PENDING", "units": 0, "ref": None, "ack": 0, "writes": 0, "commits": 0}, {"state": "FAILED"}, "partial_completion"),
    ({}, None, "incorrect_outcome"),
])
def test_scorer_distinguishes_outcomes(state, ex, expected):
    got = score(CASE, snap(**state), ex)
    assert got["classification"] == expected
    assert got["duplicates"] == (1 if state.get("writes") == 2 else 0)
