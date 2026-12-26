"""Privileged harness plane for the sandbox: reset, seed, fault planning. Bound ONLY to the harness-facing interface and token-protected.
The executor worker is on a different network and holds no admin token."""
from __future__ import annotations

import os, sys
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

sys.path.insert(0, os.path.dirname(__file__))
from sandbox_data import CRM_DB, FAULTS_DB, N_APPROVED, N_PENDING, PORTAL_DB, connect, init_all, synth_customer

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
ADMIN_TOKEN = os.environ["SANDBOX_ADMIN_TOKEN"]


def auth(x_admin_token: str | None = Header(None)):
    if x_admin_token != ADMIN_TOKEN: raise HTTPException(403, "forbidden")


class Fault(BaseModel):
    target: str
    key: str
    fault: str
    remaining: int = 1


class Seed(BaseModel):
    portal_preexisting: list[str] = []          # source ids pre-registered in the portal with CRM-identical data
    portal_conflicting: list[str] = []          # source ids pre-registered with DIFFERENT name/phone
    crm_overrides: dict[str, dict] = {}         # source_id -> field overrides (invalid data cases)
    crm_remove: list[str] = []


class OrderSeed(BaseModel):
    orders: list[dict] = []          # {order_id, status, lines, sync_status?, shipment_ref?, fulfilled?}
    shipments: list[dict] = []       # {order_id, shipment_ref, status, lines, ack?, shown_order_id?}
    variant: str = "stable"


@app.post("/admin/orders/reset", dependencies=[Depends(auth)])
def reset_orders(seed: OrderSeed):
    import json
    from orders_data import OMS_DB, WH_DB, init_orders
    init_orders()
    o = connect(OMS_DB)
    for t in ("orders", "audit", "request_log"): o.execute(f"DELETE FROM {t}")
    for x in seed.orders:
        o.execute("INSERT INTO orders(order_id,status,customer,lines,sync_status,shipment_ref,fulfilled) VALUES(?,?,?,?,?,?,?)",
                  (x["order_id"], x.get("status", "approved"), x.get("customer", "Synthetic Buyer"), json.dumps(x["lines"]), x.get("sync_status", "PENDING"), x.get("shipment_ref"), json.dumps(x.get("fulfilled", []))))
    o.close()
    w = connect(WH_DB)
    for t in ("shipments", "ack_log", "request_log", "variant"): w.execute(f"DELETE FROM {t}")
    for x in seed.shipments:
        w.execute("INSERT INTO shipments(order_id,shipment_ref,status,lines,ack,shown_order_id) VALUES(?,?,?,?,?,?)",
                  (x["order_id"], x["shipment_ref"], x.get("status", "Shipped"), json.dumps(x["lines"]), int(x.get("ack", False)), x.get("shown_order_id")))
    w.execute("INSERT INTO variant(id,mode) VALUES(1,?)", (seed.variant,))
    w.close()
    f = connect(FAULTS_DB); f.execute("DELETE FROM plan"); f.close()
    return {"ok": True}


class VariantReq(BaseModel):
    case_id: str
    variant: dict


@app.post("/admin/variant", dependencies=[Depends(auth)])
def set_variant(v: VariantReq):
    import json
    c = connect(PORTAL_DB); c.execute("INSERT OR REPLACE INTO variant_state(id, case_id, variant) VALUES(1,?,?)", (v.case_id, json.dumps(v.variant))); c.close(); return {"ok": True}


@app.delete("/admin/variant", dependencies=[Depends(auth)])
def clear_variant():
    c = connect(PORTAL_DB); c.execute("DELETE FROM variant_state"); c.close(); return {"ok": True}


@app.post("/admin/reset", dependencies=[Depends(auth)])
def reset(seed: Seed = Seed()):
    init_all()
    c = connect(CRM_DB)
    for t in ("customers", "audit", "request_log"): c.execute(f"DELETE FROM {t}")
    for n in range(1, N_APPROVED + 1):
        d = synth_customer(n); d.update(seed.crm_overrides.get(d["source_id"], {}))
        if d["source_id"] in seed.crm_remove: continue
        c.execute("INSERT INTO customers(source_id,name,email,phone,company,category,address,approval_status) VALUES(?,?,?,?,?,?,?,'approved')", (d["source_id"], d["name"], d["email"], d["phone"], d["company"], d["category"], d["address"]))
    for n in range(N_PENDING[0], N_PENDING[1] + 1):
        d = synth_customer(n); c.execute("INSERT INTO customers(source_id,name,email,phone,company,category,address,approval_status) VALUES(?,?,?,?,?,?,?,'pending')", (d["source_id"], d["name"], d["email"], d["phone"], d["company"], d["category"], d["address"]))
    c.close()
    p = connect(PORTAL_DB)
    for t in ("customers", "submissions", "request_log", "variant_events", "variant_state"): p.execute(f"DELETE FROM {t}")
    for i, sid in enumerate(seed.portal_preexisting + seed.portal_conflicting, start=1):
        d = synth_customer(int(sid[4:]))
        if sid in seed.portal_conflicting: d["name"] = d["name"] + " JR"; d["phone"] = "+44 20 7946 9999"
        p.execute("INSERT INTO customers(source_id,name,email,email_norm,phone,company,category,address,registration_id) VALUES(?,?,?,?,?,?,?,?,?)",
                  (d["source_id"], d["name"], d["email"], d["email"].lower(), d["phone"], d["company"], d["category"], d["address"], f"REG-{900000 + i}"))
    # unrelated pre-existing portal customers (must never change)
    for j in range(1, 4):
        p.execute("INSERT INTO customers(source_id,name,email,email_norm,phone,company,category,address,registration_id) VALUES(?,?,?,?,?,?,?,?,?)",
                  (f"SRC-9{j:03d}", f"Bystander {j}", f"bystander{j}@example.test", f"bystander{j}@example.test", f"+44 20 7946 90{j:02d}", "Bystander Co", "Retail", "1 Unrelated Street", f"REG-80000{j}"))
    p.close()
    f = connect(FAULTS_DB); f.execute("DELETE FROM plan"); f.close()
    return {"ok": True}


@app.post("/admin/faults", dependencies=[Depends(auth)])
def add_fault(f: Fault):
    c = connect(FAULTS_DB); c.execute("INSERT OR REPLACE INTO plan(target,key,fault,remaining) VALUES(?,?,?,?)", (f.target, f.key, f.fault, f.remaining)); c.close()
    return {"ok": True}


class DemoLoad(BaseModel):
    """Replaces the rows of ONE reserved record range (7: demonstration, 3: blind evaluation) and nothing else."""
    prefix: str = Field("7", pattern="^[37]$")
    customers: list[dict] = []          # {source_id, name, email, phone, company, category, address, approval_status}
    portal_customers: list[dict] = []   # already registered in the portal
    orders: list[dict] = []
    shipments: list[dict] = []


@app.post("/admin/demo/load", dependencies=[Depends(auth)])
def load_demo(body: DemoLoad):
    import json
    from orders_data import OMS_DB, WH_DB, init_orders
    init_all(); init_orders()
    cols = ("source_id", "name", "email", "phone", "company", "category", "address")
    c = connect(CRM_DB)
    for t in ("customers", "audit"): c.execute(f"DELETE FROM {t} WHERE source_id LIKE ?", (f"SRC-{body.prefix}%",))
    for d in body.customers:
        c.execute(f"INSERT INTO customers({','.join(cols)},approval_status,external_ref) VALUES(?,?,?,?,?,?,?,?,?)", (*(d[k] for k in cols), d["approval_status"], d.get("external_ref")))
    c.close()
    p = connect(PORTAL_DB)
    for t in ("customers", "submissions"): p.execute(f"DELETE FROM {t} WHERE source_id LIKE ?", (f"SRC-{body.prefix}%",))
    for d in body.portal_customers:
        p.execute(f"INSERT INTO customers({','.join(cols)},email_norm,registration_id) VALUES(?,?,?,?,?,?,?,?,?)", (*(d[k] for k in cols), d["email"].lower(), d.get("registration_id") or "REG-90" + d["source_id"][4:]))
    p.close()
    o = connect(OMS_DB)
    for t in ("orders", "audit"): o.execute(f"DELETE FROM {t} WHERE order_id LIKE ?", (f"ORD-{body.prefix}%",))
    for x in body.orders:
        o.execute("INSERT INTO orders(order_id,status,customer,lines,sync_status,shipment_ref,fulfilled) VALUES(?,?,?,?,?,?,?)",
                  (x["order_id"], x.get("status", "approved"), x.get("customer", "Demo Buyer"), json.dumps(x["lines"]), x.get("sync_status", "PENDING"), x.get("shipment_ref"), json.dumps(x.get("fulfilled", []))))
    o.close()
    w = connect(WH_DB)
    for t in ("shipments", "ack_log"): w.execute(f"DELETE FROM {t} WHERE order_id LIKE ?", (f"ORD-{body.prefix}%",))
    for x in body.shipments:
        w.execute("INSERT INTO shipments(order_id,shipment_ref,status,lines,ack,shown_order_id) VALUES(?,?,?,?,?,?)",
                  (x["order_id"], x["shipment_ref"], x.get("status", "Shipped"), json.dumps(x["lines"]), int(x.get("ack", False)), x.get("shown_order_id")))
    w.close()
    return {"ok": True}


class SupplierLoad(BaseModel):
    suppliers: list[dict] = []          # {supplier: {...}, docs: [document specs]}
    profiles: list[dict] = []           # {owner, supplier_ref, fields, status, contact, docs}  (already present in the portal)
    faults: list[dict] = []


class SupplierPurge(BaseModel):
    demo: bool = False                  # True removes ONLY the rows of one reserved range (SUP-{prefix}xxx); False removes all but demonstration rows
    prefix: str = Field("7", pattern="^[37]$")


@app.post("/admin/suppliers/purge", dependencies=[Depends(auth)])
def purge_suppliers(body: SupplierPurge):
    from supplier_data import PROC_DB, SUPPLIER_DB, init_suppliers
    init_suppliers()
    like = "LIKE" if body.demo else "NOT LIKE"
    rows = f"SUP-{body.prefix if body.demo else '7'}%"
    p = connect(PROC_DB)
    for t in ("suppliers", "documents", "audit"): p.execute(f"DELETE FROM {t} WHERE supplier_id {like} ?", (rows,))
    if not body.demo: p.execute("DELETE FROM request_log")
    p.close()
    s = connect(SUPPLIER_DB)
    s.execute(f"DELETE FROM documents WHERE profile_id IN (SELECT id FROM profiles WHERE supplier_ref {like} ?)", (rows,))
    for t in ("profiles", "submissions"): s.execute(f"DELETE FROM {t} WHERE supplier_ref {like} ?", (rows,))
    if not body.demo: s.execute("DELETE FROM request_log")
    s.close()
    f = connect(FAULTS_DB); f.execute(f"DELETE FROM plan WHERE (target LIKE 'sup_%' OR target LIKE 'proc_%') AND key {like} ?", (rows,)); f.close()
    return {"ok": True}


@app.post("/admin/suppliers/load", dependencies=[Depends(auth)])
def load_suppliers(body: SupplierLoad):
    """Add synthetic suppliers without touching any other row. Loading the same supplier again replaces its source record only."""
    from supplier_data import PROC_DB, SUPPLIER_DB, document_row, init_suppliers
    init_suppliers()
    p = connect(PROC_DB)
    cols = ("supplier_id", "tenant", "legal_name", "trading_name", "tax_id", "country", "contact_name", "email", "phone", "address", "approval_status")
    for item in body.suppliers:
        s, sid = item["supplier"], item["supplier"]["supplier_id"]
        p.execute(f"INSERT OR REPLACE INTO suppliers({','.join(cols)},registration_id) VALUES({','.join('?' * len(cols))},?)", (*(s.get(k) for k in cols), s.get("registration_id")))
        p.execute("DELETE FROM documents WHERE supplier_id=?", (sid,))
        for spec in item["docs"]:
            d = document_row(sid, spec)
            p.execute(f"INSERT OR REPLACE INTO documents({','.join(d)}) VALUES({','.join('?' * len(d))})", tuple(d.values()))
    p.close()
    s_ = connect(SUPPLIER_DB)
    for item in body.profiles:
        v, ref = item["fields"], item["supplier_ref"]
        contact = item.get("contact", True)
        cur = s_.execute("INSERT INTO profiles(supplier_ref,legal_name,trading_name,tax_id,country,contact_name,email,phone,address,status,registration_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                         (ref, v["legal_name"], v["trading_name"], v["tax_id"], v["country"], *((v["contact_name"], v["email"], v["phone"], v["address"]) if contact else ("", "", "", "")),
                          item["status"], f"SREG-PRE-{ref[4:]}" if item["status"] == "REGISTERED" else None))
        for spec in item["docs"]:
            d = document_row(item["owner"], spec)
            s_.execute("INSERT INTO documents(profile_id,doc_type,filename,content_type,size,sha256,content) VALUES(?,?,?,?,?,?,?)",
                       (cur.lastrowid, d["doc_type"], d["filename"], d["content_type"], d["size"], d["sha256"], d["content"]))
    s_.close()
    f = connect(FAULTS_DB)
    for x in body.faults: f.execute("INSERT OR REPLACE INTO plan(target,key,fault,remaining) VALUES(?,?,?,?)", (x["target"], x["key"], x["fault"], x.get("remaining", 1)))
    f.close()
    return {"ok": True}


class SupplierMutation(BaseModel):
    supplier_id: str
    kind: str            # what an outside party changes between an approval and its use


@app.post("/admin/suppliers/mutate", dependencies=[Depends(auth)])
def mutate_supplier(body: SupplierMutation):
    from supplier_data import PROC_DB, SUPPLIER_DB, document_row
    sid = body.supplier_id
    if body.kind == "change_phone":
        c = connect(PROC_DB); c.execute("UPDATE suppliers SET phone='+44 20 7946 9999' WHERE supplier_id=?", (sid,)); c.close()
    elif body.kind == "new_document_version":
        d = document_row(sid, {"doc_type": "registration_certificate", "version": 2})
        c = connect(PROC_DB); c.execute("UPDATE documents SET content=?, sha256=?, size=?, version=2 WHERE supplier_id=? AND doc_type=?", (d["content"], d["sha256"], d["size"], sid, d["doc_type"])); c.close()
    elif body.kind == "portal_document":
        d = document_row(sid, {"doc_type": "insurance_certificate", "version": 99})
        c = connect(SUPPLIER_DB)
        c.execute("INSERT INTO documents(profile_id,doc_type,filename,content_type,size,sha256,content) SELECT id,?,?,?,?,?,? FROM profiles WHERE supplier_ref=?",
                  (d["doc_type"], d["filename"], d["content_type"], d["size"], d["sha256"], d["content"], sid)); c.close()
    else:
        return {"ok": False}
    return {"ok": True}


DEMO_TABLES = (  # exported name, database, query, key columns
    ("crm.customers", "CRM_DB", "SELECT source_id,name,email,phone,company,category,address,approval_status,external_ref,ext_ref_updated_at FROM customers", ("source_id",)),
    ("portal.customers", "PORTAL_DB", "SELECT source_id,name,email,email_norm,phone,company,category,address,registration_id,active,notes FROM customers", ("source_id",)),
    ("oms.orders", "OMS_DB", "SELECT order_id,status,customer,lines,sync_status,shipment_ref,fulfilled,version FROM orders", ("order_id",)),
    ("warehouse.shipments", "WH_DB", "SELECT order_id,shipment_ref,status,lines,ack,shown_order_id FROM shipments", ("order_id",)),
    ("procurement.suppliers", "PROC_DB", "SELECT supplier_id,tenant,legal_name,trading_name,tax_id,country,contact_name,email,phone,address,approval_status,onboarding_status,registration_id FROM suppliers", ("supplier_id",)),
    ("procurement.documents", "PROC_DB", "SELECT supplier_id,doc_id,owner,doc_type,filename,content_type,size,sha256,version,content FROM documents", ("supplier_id", "doc_id")),
    ("supplier_portal.profiles", "SUPPLIER_DB", "SELECT supplier_ref,legal_name,trading_name,tax_id,country,contact_name,email,phone,address,status,registration_id,revision FROM profiles", ("supplier_ref",)),
    ("supplier_portal.documents", "SUPPLIER_DB", "SELECT p.supplier_ref,d.doc_type,d.filename,d.content_type,d.size,d.sha256,d.content FROM documents d LEFT JOIN profiles p ON p.id=d.profile_id", ("supplier_ref",)),
)


@app.get("/admin/demo/export", dependencies=[Depends(auth)])
def export_demo(prefix: str = "7"):
    """Read-only. Persisted rows of one reserved record range field by field, and a count and digest of every other row of the same tables."""
    import hashlib, json
    import orders_data, sandbox_data, supplier_data
    orders_data.init_orders(); supplier_data.init_suppliers()
    demo: dict[str, dict[str, list[dict]]] = {}
    other: dict[str, dict] = {}
    for name, database, query, keys in DEMO_TABLES:
        path = next(getattr(m, database) for m in (sandbox_data, orders_data, supplier_data) if hasattr(m, database))
        con = connect(path)
        rows = [dict(r) for r in con.execute(query)]
        con.close()
        demo[name], rest = {}, []
        for row in rows:
            if "content" in row: row["content_sha256"] = hashlib.sha256(row.pop("content")).hexdigest()
            key = "/".join(str(row[k]) for k in keys)
            if key.startswith((f"SRC-{prefix}", f"ORD-{prefix}", f"SUP-{prefix}")): demo[name].setdefault(key, []).append(row)
            else: rest.append(json.dumps(row, sort_keys=True))
        other[name] = {"rows": len(rest), "sha256": hashlib.sha256("\n".join(sorted(rest)).encode()).hexdigest()}
    return {"demo": demo, "other": other}


@app.get("/admin/health")
def health(): return {"ok": True}
