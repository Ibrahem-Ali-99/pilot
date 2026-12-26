"""Synthetic order management system: bearer-auth REST API with optimistic versioning and an append-only audit."""
from __future__ import annotations

import json
import os
import re
import sys
from typing import Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "common")); sys.path.insert(0, "/app/sandbox/common")
from orders_data import OMS_DB, connect, init_orders
from sandbox_data import take_fault

app = FastAPI(title="Sandbox OMS", docs_url=None, redoc_url=None, openapi_url=None)
TOKEN = os.environ["OMS_TOKEN"]
SHIP_RE = re.compile(r"^SHP-\d{6}$")


def auth(authorization: Optional[str] = Header(None)) -> None:
    if authorization != f"Bearer {TOKEN}": raise HTTPException(401, "unauthorized")


class Line(BaseModel):
    sku: str
    qty: int


class Fulfilment(BaseModel):
    outcome: Literal["full", "partial"]
    shipment_ref: str
    lines: list[Line]
    expected_version: int


@app.on_event("startup")
def _i() -> None: init_orders()


@app.middleware("http")
async def log(request: Request, call_next):
    resp = await call_next(request)
    if request.url.path != "/health":
        try:
            c = connect(OMS_DB); c.execute("INSERT INTO request_log(method,path,status) VALUES(?,?,?)", (request.method, request.url.path, resp.status_code)); c.close()
        except Exception: pass
    return resp


@app.get("/health")
def health(): return {"ok": True}


def _order(c, order_id: str):
    r = c.execute("SELECT * FROM orders WHERE order_id=?", (order_id,)).fetchone()
    if not r: raise HTTPException(404, "not found")
    return r


@app.get("/orders/{order_id}", dependencies=[Depends(auth)])
def get_order(order_id: str):
    if take_fault("oms_get", order_id) == "unavailable": return JSONResponse({"detail": "temporarily unavailable"}, status_code=503)
    c = connect(OMS_DB)
    try: r = _order(c, order_id)
    finally: c.close()
    return {"order_id": r["order_id"], "status": r["status"], "customer": r["customer"], "lines": json.loads(r["lines"])}


@app.get("/orders/{order_id}/fulfillment", dependencies=[Depends(auth)])
def get_fulfillment(order_id: str):
    c = connect(OMS_DB)
    try: r = _order(c, order_id)
    finally: c.close()
    lines = json.loads(r["fulfilled"])
    return {"order_id": order_id, "sync_status": r["sync_status"], "shipment_ref": r["shipment_ref"], "lines": lines, "fulfilled_units": sum(x["qty"] for x in lines), "version": r["version"]}


@app.put("/orders/{order_id}/fulfillment", dependencies=[Depends(auth)])
def set_fulfillment(order_id: str, body: Fulfilment):
    fault = take_fault("oms_put", order_id)
    if fault == "unavailable": return JSONResponse({"detail": "temporarily unavailable"}, status_code=503)
    if fault == "reject": return JSONResponse({"detail": "order is locked"}, status_code=422)
    if not SHIP_RE.match(body.shipment_ref): raise HTTPException(422, "invalid shipment_ref")
    status = "SYNCED" if body.outcome == "full" else "PARTIAL"
    lines = sorted(({"sku": x.sku, "qty": x.qty} for x in body.lines), key=lambda x: x["sku"])
    c = connect(OMS_DB)
    try:
        c.execute("BEGIN IMMEDIATE")
        r = _order(c, order_id)
        if fault == "concurrent_change":                                    # another system edited the order after it was read
            c.execute("UPDATE orders SET version=version+1 WHERE order_id=?", (order_id,)); r = _order(c, order_id)
        if r["status"] != "approved": raise HTTPException(409, "order not approved")
        ordered = {x["sku"]: x["qty"] for x in json.loads(r["lines"])}
        if any(x["qty"] < 0 or x["qty"] > ordered.get(x["sku"], -1) for x in lines): raise HTTPException(422, "lines exceed the order")
        same = (r["sync_status"], r["shipment_ref"], json.loads(r["fulfilled"])) == (status, body.shipment_ref, lines)
        if not same:                                                        # repeating the current state is a no-op
            if r["version"] != body.expected_version:
                c.execute("COMMIT")
                raise HTTPException(409, "version conflict")
            c.execute("UPDATE orders SET sync_status=?, shipment_ref=?, fulfilled=?, version=version+1 WHERE order_id=?", (status, body.shipment_ref, json.dumps(lines), order_id))
            c.execute("INSERT INTO audit(order_id,old,new) VALUES(?,?,?)", (order_id, r["sync_status"], status))
        c.execute("COMMIT")
    finally:
        c.close()
    if fault == "lose_response": return JSONResponse({"detail": "gateway timeout"}, status_code=504)        # committed, acknowledgement lost
    return {"order_id": order_id, "sync_status": status}
