"""Synthetic warehouse portal: server-rendered, cookie session, no machine API. Interface variants are selected only through the admin plane."""
from __future__ import annotations

import hmac
import html
import json
import os
import secrets
import sys
import time

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "common")); sys.path.insert(0, "/app/sandbox/common")
from orders_data import WH_DB, connect, init_orders
from sandbox_data import take_fault

app = FastAPI(title="Warehouse Portal", docs_url=None, redoc_url=None, openapi_url=None)
USER, PASSWORD = os.environ["WH_USER"], os.environ["WH_PASSWORD"]
SESSIONS: dict[str, float] = {}
E = html.escape


@app.on_event("startup")
def _i() -> None: init_orders()


@app.middleware("http")
async def log(request: Request, call_next):
    resp = await call_next(request)
    if request.url.path != "/health":
        try:
            c = connect(WH_DB); c.execute("INSERT INTO request_log(method,path,status) VALUES(?,?,?)", (request.method, request.url.path, resp.status_code)); c.close()
        except Exception: pass
    return resp


def authed(r: Request) -> bool:
    sid = r.cookies.get("sid"); return bool(sid and sid in SESSIONS and time.time() - SESSIONS[sid] < 3600)


def variant() -> str:
    c = connect(WH_DB)
    try: r = c.execute("SELECT mode FROM variant WHERE id=1").fetchone()
    finally: c.close()
    return r["mode"] if r else "stable"


def shell(title: str, body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(f"<!doctype html><html lang=en><head><meta charset=utf-8><title>{E(title)}</title></head><body><header><nav><a href='/shipments'>Shipments</a></nav></header><main>{body}</main></body></html>", status_code=status)


@app.get("/health")
def health(): return {"ok": True}


@app.get("/login")
def login_form():
    return shell("Sign in", "<h1>Sign in</h1><form method=post action=/login><label for=u>Username</label><input id=u name=username><label for=p>Password</label><input id=p name=password type=password><button type=submit>Sign in</button></form>")


@app.post("/login")
def login(username: str = Form(""), password: str = Form("")):
    if hmac.compare_digest(username, USER) and hmac.compare_digest(password, PASSWORD):
        sid = secrets.token_urlsafe(24); SESSIONS[sid] = time.time()
        r = RedirectResponse("/shipments", status_code=303); r.set_cookie("sid", sid, httponly=True, samesite="strict"); return r
    return RedirectResponse("/login", status_code=303)


@app.get("/shipments")
def search(request: Request, q: str = ""):
    if not authed(request): return RedirectResponse("/login", status_code=303)
    table = ""
    if q.strip():
        c = connect(WH_DB); rows = c.execute("SELECT id,order_id,shipment_ref FROM shipments WHERE order_id=? ORDER BY id", (q.strip(),)).fetchall(); c.close()
        table = ("<table><caption>Search results</caption><thead><tr><th>Order number</th><th>Shipment</th></tr></thead><tbody>" + "".join(
            f"<tr><td><a href='/shipments/{r['id']}'>{E(r['order_id'])}</a></td><td>{E(r['shipment_ref'])}</td></tr>" for r in rows) + "</tbody></table>") if rows else "<p>No shipments found.</p>"
    return shell("Shipments", f"<h1>Shipments</h1><form method=get action=/shipments role=search><label for=q>Order number</label><input id=q name=q value='{E(q)}' type=search><button type=submit>Search</button></form>{table}")


@app.get("/shipments/{sid}")
def detail(request: Request, sid: int):
    if not authed(request): return RedirectResponse("/login", status_code=303)
    c = connect(WH_DB); r = c.execute("SELECT * FROM shipments WHERE id=?", (sid,)).fetchone(); c.close()
    if not r: return shell("Not found", "<h1>Not found</h1>", 404)
    if take_fault("wh_view", r["order_id"]) == "unavailable": return shell("Unavailable", "<h1>503</h1><p role=alert>Temporarily unavailable.</p>", 503)
    mode = variant()
    fields = [("Order number", r["shown_order_id"] or r["order_id"]), ("Shipment reference", r["shipment_ref"]), ("Shipment status", r["status"]),
              ("Acknowledgement", "Acknowledged" if r["ack"] else "Not acknowledged")]
    head, rows = ["SKU", "Quantity"], [[x["sku"], str(x["qty"])] for x in json.loads(r["lines"])]
    button = "Acknowledge sync"
    if mode == "reordered": fields = fields[::-1] + [("Carrier", "Synthetic Freight")]; head = head[::-1]; rows = [x[::-1] for x in rows]      # supported change
    if mode == "relabelled_fields": fields = [(f"{label} (new)", v) for label, v in fields]                                                  # unsupported change
    if mode == "relabelled_action": button = "Confirm"                                                                                      # unsupported change
    dl = "".join(f"<dt>{E(k)}</dt><dd>{E(v)}</dd>" for k, v in fields)
    table = "<table><caption>Lines</caption><thead><tr>" + "".join(f"<th>{h}</th>" for h in head) + "</tr></thead><tbody>" + "".join(
        "<tr>" + "".join(f"<td>{E(v)}</td>" for v in row) + "</tr>" for row in rows) + "</tbody></table>"
    form = "" if r["ack"] else f"<form method=post action=/shipments/ack><input type=hidden name=shipment_id value='{sid}'><button type=submit>{button}</button></form>"
    return shell(f"Shipment {r['shipment_ref']}", f"<h1>Shipment {E(r['shipment_ref'])}</h1><dl>{dl}</dl>{table}{form}")


@app.post("/shipments/ack")
def ack(request: Request, shipment_id: int = Form(...)):
    if not authed(request): return RedirectResponse("/login", status_code=303)
    c = connect(WH_DB)
    try:
        r = c.execute("SELECT order_id FROM shipments WHERE id=?", (shipment_id,)).fetchone()
        if not r: return shell("Not found", "<h1>Not found</h1>", 404)
        fault = take_fault("wh_ack", r["order_id"])
        if fault == "unavailable": return shell("Unavailable", "<h1>503</h1><p role=alert>Temporarily unavailable.</p>", 503)
        c.execute("BEGIN IMMEDIATE")
        if not c.execute("UPDATE shipments SET ack=1 WHERE id=? AND ack=0", (shipment_id,)).rowcount:
            c.execute("INSERT INTO ack_log(order_id,outcome) VALUES(?,'duplicate_rejected')", (r["order_id"],)); c.execute("COMMIT")
            return shell("Duplicate", "<h1>Already acknowledged</h1>", 409)
        c.execute("INSERT INTO ack_log(order_id,outcome) VALUES(?,'committed')", (r["order_id"],)); c.execute("COMMIT")
    finally:
        c.close()
    if fault == "lose_confirmation": return shell("Gateway timeout", "<h1>504</h1><p role=alert>The request may not have completed.</p>", 504)
    return RedirectResponse(f"/shipments/{shipment_id}", status_code=303)
