"""`pilot_demo.py validate` compares every seeded record type and field with the persisted rows, and reset restores altered and
stale demonstration records without touching any other row. The sandbox databases here are real (temporary) files."""
import json
import os
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]

SCENARIO = r"""
import json
import admin_app, pilot_demo as demo, sandbox_data
from orders_data import OMS_DB, WH_DB
from supplier_data import PROC_DB, SUPPLIER_DB
connect = sandbox_data.connect

def seed():
    r = demo.records()
    admin_app.load_demo(admin_app.DemoLoad(**{k: r[k] for k in ("customers", "portal_customers", "orders", "shipments")}))
    admin_app.purge_suppliers(admin_app.SupplierPurge(demo=True))
    admin_app.load_suppliers(admin_app.SupplierLoad(suppliers=r["suppliers"], profiles=r["profiles"]))

def bystanders():
    c = sandbox_data.synth_customer(11)
    cols = ("source_id", "name", "email", "phone", "company", "category", "address")
    db = connect(sandbox_data.CRM_DB); db.execute(f"INSERT INTO customers({','.join(cols)},approval_status) VALUES(?,?,?,?,?,?,?,'approved')", [c[k] for k in cols]); db.close()
    db = connect(OMS_DB); db.execute("INSERT INTO orders(order_id,status,customer,lines) VALUES('ORD-100','approved','Other','[]')"); db.close()
    db = connect(SUPPLIER_DB); db.execute("INSERT INTO profiles(supplier_ref,legal_name,trading_name,tax_id,country) VALUES('SUP-0001','A','A','X1','GB')"); db.close()

def problems():
    return demo.state_problems(demo.expected_state(demo.records()), admin_app.export_demo()["demo"])

def alter():
    for path, sql in (
        (sandbox_data.CRM_DB, "UPDATE customers SET address='1 Other Road' WHERE source_id='SRC-7001'"),
        (sandbox_data.PORTAL_DB, "UPDATE customers SET registration_id='REG-D7025' WHERE source_id='SRC-7025'"),
        (OMS_DB, "UPDATE orders SET sync_status='SYNCED' WHERE order_id='ORD-70001'"),
        (WH_DB, "UPDATE shipments SET status='Cancelled' WHERE order_id='ORD-70001'"),
        (PROC_DB, "UPDATE suppliers SET tax_id='GB999' WHERE supplier_id='SUP-7001'"),
        (PROC_DB, "UPDATE documents SET content=x'00' WHERE supplier_id='SUP-7002' AND doc_type='tax_certificate'"),
        (SUPPLIER_DB, "UPDATE profiles SET status='DRAFT' WHERE supplier_ref='SUP-7021'"),
        (SUPPLIER_DB, "UPDATE documents SET filename='renamed.pdf' WHERE profile_id=(SELECT id FROM profiles WHERE supplier_ref='SUP-7025')"),
        # stale: rows a run or an outside change left behind
        (sandbox_data.PORTAL_DB, "INSERT INTO customers(source_id,name,email,email_norm,phone,company,category,address) VALUES('SRC-7999','n','e','e','p','c','k','a')"),
        (SUPPLIER_DB, "INSERT INTO profiles(supplier_ref,legal_name,trading_name,tax_id,country) VALUES('SUP-7999','A','A','X2','GB')"),
    ):
        db = connect(path); assert db.execute(sql).rowcount >= 1, sql; db.close()

admin_app.init_all(); seed(); bystanders()
out = {"intact": problems(), "other_before": admin_app.export_demo()["other"]}
alter()
out["altered"] = problems()
seed()
out["after_reset"] = problems()
out["other_after"] = admin_app.export_demo()["other"]
print(json.dumps(out))
"""


def test_validate_sees_every_record_type_and_reset_restores_only_demo_rows(tmp_path):
    env = {**os.environ, "SANDBOX_DATA": str(tmp_path), "SANDBOX_ADMIN_TOKEN": "test",
           "PYTHONPATH": os.pathsep.join(str(ROOT / p) for p in ("sandbox/common", "scripts", "benchmarks", "benchmarks/phase3"))}
    r = subprocess.run([sys.executable, "-c", SCENARIO], env=env, capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout.splitlines()[-1])
    assert out["intact"] == []
    found = "\n".join(out["altered"])
    for expected in ("crm.customers SRC-7001: address", "portal.customers SRC-7025: registration_id", "oms.orders ORD-70001: sync_status",
                     "warehouse.shipments ORD-70001: status", "procurement.suppliers SUP-7001: tax_id", "procurement.documents SUP-7002",
                     "supplier_portal.profiles SUP-7021: status", "supplier_portal.documents SUP-7025: filename",
                     "portal.customers SRC-7999: not part of the seed", "supplier_portal.profiles SUP-7999: not part of the seed"):
        assert expected in found, f"{expected} not reported in:\n{found}"
    assert len(out["altered"]) == 10, found
    assert out["after_reset"] == []
    assert out["other_after"] == out["other_before"]
    assert out["other_before"]["crm.customers"]["rows"] == 1 and out["other_before"]["oms.orders"]["rows"] == 1


OTHER_RANGE = r"""
import json
import admin_app, pilot_demo as demo, sandbox_data
admin_app.init_all()
r = demo.records()
admin_app.load_demo(admin_app.DemoLoad(**{k: r[k] for k in ("customers", "portal_customers", "orders", "shipments")}))
c = {"source_id": "SRC-3001", "name": "Zo\u00eb", "email": "z@example.test", "phone": "+44 1", "company": "Co", "category": "Retail", "address": "1 Road", "approval_status": "approved",
     "external_ref": "REG-123456", "registration_id": "REG-123456"}
body = admin_app.DemoLoad(prefix="3", customers=[c], portal_customers=[c], orders=[{"order_id": "ORD-30001", "lines": []}], shipments=[])
admin_app.load_demo(body); admin_app.load_demo(body)
admin_app.load_suppliers(admin_app.SupplierLoad(suppliers=[{"supplier": {**r["suppliers"][0]["supplier"], "supplier_id": "SUP-3001"}, "docs": []}]))
before = admin_app.export_demo(prefix="3")
admin_app.purge_suppliers(admin_app.SupplierPurge(demo=True, prefix="3"))
out = {"mine": before["demo"], "crm_other": before["other"]["crm.customers"]["rows"],
       "after_purge": [list(admin_app.export_demo(prefix="3")["demo"]["procurement.suppliers"]), len(admin_app.export_demo()["demo"]["crm.customers"])]}
print(json.dumps(out))
"""


def test_a_second_record_range_is_loaded_exported_and_purged_on_its_own(tmp_path):
    env = {**os.environ, "SANDBOX_DATA": str(tmp_path), "SANDBOX_ADMIN_TOKEN": "test",
           "PYTHONPATH": os.pathsep.join(str(ROOT / p) for p in ("sandbox/common", "scripts", "benchmarks", "benchmarks/phase3"))}
    r = subprocess.run([sys.executable, "-c", OTHER_RANGE], env=env, capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout.splitlines()[-1])
    assert list(out["mine"]["crm.customers"]) == ["SRC-3001"] and list(out["mine"]["oms.orders"]) == ["ORD-30001"]
    assert out["mine"]["crm.customers"]["SRC-3001"][0]["external_ref"] == "REG-123456"
    assert out["mine"]["portal.customers"]["SRC-3001"][0]["registration_id"] == "REG-123456"
    assert out["crm_other"] == 30                                     # the demonstration range is "other" here, and untouched
    assert out["after_purge"] == [[], 30]
