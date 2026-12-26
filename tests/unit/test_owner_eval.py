"""The owner's evaluation tool must offer values that the product accepts when the owner just presses Enter."""
import pathlib
import sys
from types import SimpleNamespace

sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[2] / p) for p in ("scripts", "sandbox/common")]
import owner_eval as E  # noqa: E402

from pilot.workflows.registration import definition_dict  # noqa: E402


def test_the_default_customer_category_is_one_the_workflow_accepts(monkeypatch, tmp_path):
    loaded = {}
    done = SimpleNamespace(json=lambda: {"id": "e", "state": "SUCCEEDED", "error_message": None}, raise_for_status=lambda: None)
    monkeypatch.setattr(E, "HOME", tmp_path)
    monkeypatch.setattr(E, "admin", lambda service, path, body: loaded.update(body))
    monkeypatch.setattr(E, "submitter", lambda: SimpleNamespace(post=lambda *a, **k: done, get=lambda *a, **k: done))
    monkeypatch.setattr(E, "export", lambda prefix: {"portal.customers": {}})
    E.add("customer", True)
    checks = next(s for s in definition_dict()["steps"] if s["id"] == "validate_customer")["assertions"]
    allowed = next(c["right"] for c in checks if c["left"]["ref"].endswith(".category"))
    assert loaded["customers"][0]["category"] in str(allowed)


def test_decisions_made_in_the_web_interface_are_the_owners_and_nobody_elses():
    requests = {"SUP-6001": {"execution_id": "e1"}, "SUP-6002": {"execution_id": "e2"}, "SUP-6003": {"execution_id": "e3"}, "SUP-6004": {"execution_id": "e4"}}
    approvals = [{"execution_id": "e1", "status": "CONSUMED", "decided_by_name": "demo-owner", "reason": "fine"},
                 {"execution_id": "e2", "status": "REJECTED", "decided_by_name": "demo-owner", "reason": "wrong country"},
                 {"execution_id": "e3", "status": "CONSUMED", "decided_by_name": "demo-appr", "reason": "a test account"},
                 {"execution_id": "e4", "status": "PENDING", "decided_by_name": None, "reason": None},
                 {"execution_id": "other", "status": "REJECTED", "decided_by_name": "demo-owner", "reason": "not part of this evaluation"}]
    got = E.decided_in_app(approvals, requests, "demo-owner")
    assert {sid: row["decision"] for sid, row in got.items()} == {"SUP-6001": "approve", "SUP-6002": "reject"}
