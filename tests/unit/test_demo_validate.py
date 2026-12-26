"""`pilot_demo.py validate`: the application APIs exist only on the internal network (the host ports are admin planes), so the
read-back has to run inside a container that is on it."""
import hashlib
import json
import pathlib
import sys
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "scripts"))
import pilot_demo as demo  # noqa: E402


class FakeApi:
    ANSWERS = {"/v1/catalog/workflows": [{"workflow_id": w} for w in ("register_customer", "sync_fulfillment", "register_supplier")],
               "/v1/connections": [{"name": n, "status": "active"} for n in ("crm", "portal", "oms", "warehouse", "procurement", "supplier_portal")],
               "/v1/approval-policies": [{"workflow_id": "register_supplier", "enabled": True}]}

    def __enter__(self): return self
    def __exit__(self, *a): return False
    def get(self, path): return SimpleNamespace(json=lambda: self.ANSWERS[path])


def applications(missing: str = ""):
    """What the applications would answer for an intact seed; `missing` removes one customer."""
    records = demo.records()
    docs = {s["supplier"]["supplier_id"]: {d["doc_id"]: d for d in (demo.document_row(s["supplier"]["supplier_id"], x) for x in s["docs"])} for s in records["suppliers"]}

    def one(app: str, path: str) -> dict:
        parts = path.split("?")[0].strip("/").split("/")
        body, content = {}, b""
        if app == "procurement" and parts == ["suppliers"]:
            body = {"suppliers": [s["supplier"] for s in records["suppliers"] if s["supplier"]["approval_status"] == "approved"]}
        elif app == "procurement" and len(parts) == 3:
            body = {"documents": [{k: d[k] for k in ("doc_id", "doc_type", "sha256")} for d in docs[parts[1]].values()]}
        elif app == "procurement":
            content = bytes(docs[parts[1]][parts[3]]["content"])
        status = 404 if missing and parts[-1] == missing else 200
        return {"status": status, "json": body, "sha256": hashlib.sha256(content).hexdigest()}

    return lambda requests: [one(app, path) for app, path in requests]


def test_an_intact_seed_has_no_problems(monkeypatch):
    monkeypatch.setattr(demo, "api", FakeApi)
    monkeypatch.setattr(demo, "read_state", lambda: {"demo": demo.expected_state(demo.records())})
    monkeypatch.setattr(demo, "read_applications", applications())
    assert demo.validate() == []


def test_a_missing_customer_is_reported(monkeypatch):
    monkeypatch.setattr(demo, "api", FakeApi)
    monkeypatch.setattr(demo, "read_state", lambda: {"demo": demo.expected_state(demo.records())})
    monkeypatch.setattr(demo, "read_applications", applications(missing="SRC-7003"))
    assert demo.validate() == ["SRC-7003: customer missing"]


def test_applications_are_read_from_inside_the_worker_container(monkeypatch):
    seen = {}

    def run(cmd, **kw):
        seen["cmd"], seen["input"] = cmd, kw["input"]
        return SimpleNamespace(returncode=0, stdout=json.dumps([{"status": 200, "json": {}, "sha256": ""}]), stderr="")

    monkeypatch.setattr(demo.subprocess, "run", run)
    assert demo.read_applications([("crm", "/customers/SRC-7001")])[0]["status"] == 200
    assert seen["cmd"][:4] == ["docker", "exec", "-i", demo.D.container("worker")]
    assert json.loads(seen["input"]) == [["crm", "/customers/SRC-7001"]]
