"""Phase 1 Source CRM: bearer-auth REST API over synthetic data."""
from __future__ import annotations

import os, re, sys
from typing import Optional
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "common")); sys.path.insert(0, "/app/sandbox/common")
from sandbox_data import CRM_DB, connect, init_all, take_fault

app = FastAPI(title="Sandbox CRM", docs_url=None, redoc_url=None, openapi_url=None)
TOKEN = os.environ["CRM_TOKEN"]
REF_RE = re.compile(r"^REG-\d{6}$")


def auth(authorization: Optional[str] = Header(None)) -> None:
    if authorization != f"Bearer {TOKEN}": raise HTTPException(401, "unauthorized")


class RefUpdate(BaseModel):
    external_ref: str


@app.on_event("startup")
def _i() -> None: init_all()


@app.middleware("http")
async def log(request: Request, call_next):
    resp = await call_next(request)
    if request.url.path != "/health":
        try:
            c = connect(CRM_DB); c.execute("INSERT INTO request_log(method,path,status) VALUES(?,?,?)", (request.method, request.url.path, resp.status_code)); c.close()
        except Exception: pass
    return resp


@app.get("/health")
def health(): return {"ok": True}


@app.get("/customers/{source_id}", dependencies=[Depends(auth)])
def get_customer(source_id: str):
    c = connect(CRM_DB); r = c.execute("SELECT * FROM customers WHERE source_id=?", (source_id,)).fetchone(); c.close()
    if not r: raise HTTPException(404, "not found")
    return dict(r)


@app.put("/customers/{source_id}/external-ref", dependencies=[Depends(auth)])
def set_ref(source_id: str, body: RefUpdate):
    if not REF_RE.match(body.external_ref): raise HTTPException(422, "invalid external_ref format")
    fault = take_fault("crm_put", source_id)
    if fault == "unavailable": return JSONResponse({"detail": "temporarily unavailable"}, status_code=503)
    c = connect(CRM_DB)
    try:
        r = c.execute("SELECT external_ref, approval_status FROM customers WHERE source_id=?", (source_id,)).fetchone()
        if not r: raise HTTPException(404, "not found")
        if r["approval_status"] != "approved": raise HTTPException(409, "customer not approved")
        if r["external_ref"] and r["external_ref"] != body.external_ref: raise HTTPException(409, "external_ref already set to a different value")
        if r["external_ref"] != body.external_ref:        # idempotent: same value is a no-op
            c.execute("UPDATE customers SET external_ref=?, ext_ref_updated_at=datetime('now') WHERE source_id=?", (body.external_ref, source_id))
            c.execute("INSERT INTO audit(source_id,old,new) VALUES(?,?,?)", (source_id, r["external_ref"], body.external_ref))
    finally:
        c.close()
    if fault == "lose_response":
        return JSONResponse({"detail": "gateway timeout"}, status_code=504)       # committed, acknowledgement lost
    return {"source_id": source_id, "external_ref": body.external_ref}


@app.get("/customers/{source_id}/sync", dependencies=[Depends(auth)])
def sync_state(source_id: str):
    c = connect(CRM_DB); r = c.execute("SELECT source_id,external_ref,ext_ref_updated_at FROM customers WHERE source_id=?", (source_id,)).fetchone(); c.close()
    if not r: raise HTTPException(404, "not found")
    return {**dict(r), "synchronized": bool(r["external_ref"])}
