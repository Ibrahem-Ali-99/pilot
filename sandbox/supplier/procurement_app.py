"""Synthetic procurement source system: bearer-token REST API. Each token sees one tenant's suppliers only; document content is served
only for the supplier that owns it."""
from __future__ import annotations

import os
import sys
from typing import Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "common")); sys.path.insert(0, "/app/sandbox/common")
from sandbox_data import has_fault, take_fault
from supplier_data import PROC_DB, connect, init_suppliers

app = FastAPI(title="Sandbox Procurement", docs_url=None, redoc_url=None, openapi_url=None)
TOKENS = {os.environ[f"PROC_TOKEN_{t}"]: t.lower() for t in ("TA", "TB", "DEMO")}
META = "doc_id, doc_type, filename, content_type, size, sha256, version"


def tenant(authorization: Optional[str] = Header(None)) -> str:
    t = TOKENS.get((authorization or "").removeprefix("Bearer "))
    if not t: raise HTTPException(401, "unauthorized")
    return t


@app.on_event("startup")
def _i() -> None: init_suppliers()


@app.middleware("http")
async def log(request: Request, call_next):
    resp = await call_next(request)
    if request.url.path != "/health":
        c = connect(PROC_DB); c.execute("INSERT INTO request_log(method,path,status) VALUES(?,?,?)", (request.method, request.url.path, resp.status_code)); c.close()
    return resp


@app.get("/health")
def health(): return {"ok": True}


def _row(c, supplier_id: str, t: str):
    r = c.execute("SELECT * FROM suppliers WHERE supplier_id=? AND tenant=?", (supplier_id, t)).fetchone()
    if not r: raise HTTPException(404, "not found")        # another tenant's supplier is indistinguishable from a missing one
    return r


@app.get("/suppliers")
def list_suppliers(status: str = "approved", limit: int = 50, offset: int = 0, t: str = Depends(tenant)):
    c = connect(PROC_DB)
    rows = c.execute("SELECT supplier_id, legal_name, approval_status, onboarding_status FROM suppliers WHERE tenant=? AND approval_status=? ORDER BY supplier_id LIMIT ? OFFSET ?",
                     (t, status, max(1, min(limit, 200)), max(0, offset))).fetchall()
    c.close()
    return {"suppliers": [dict(r) for r in rows]}


@app.get("/suppliers/{supplier_id}")
def get_supplier(supplier_id: str, t: str = Depends(tenant)):
    c = connect(PROC_DB)
    try: r = dict(_row(c, supplier_id, t))
    finally: c.close()
    return {k: r[k] for k in ("supplier_id", "legal_name", "trading_name", "tax_id", "country", "contact_name", "email", "phone", "address", "approval_status")}


@app.get("/suppliers/{supplier_id}/documents")
def list_documents(supplier_id: str, t: str = Depends(tenant)):
    c = connect(PROC_DB)
    try:
        _row(c, supplier_id, t)
        rows = c.execute(f"SELECT {META} FROM documents WHERE supplier_id=? ORDER BY doc_type, doc_id", (supplier_id,)).fetchall()
    finally: c.close()
    return {"supplier_id": supplier_id, "documents": [dict(r) for r in rows]}


@app.get("/suppliers/{supplier_id}/documents/{doc_id}/content")
def document_content(supplier_id: str, doc_id: str, t: str = Depends(tenant)):
    c = connect(PROC_DB)
    try:
        _row(c, supplier_id, t)
        r = c.execute("SELECT content, doc_type FROM documents WHERE doc_id=? AND supplier_id=? AND owner=?", (doc_id, supplier_id, supplier_id)).fetchone()
        if not r: raise HTTPException(404, "not found")
        content = bytes(r["content"])
        if has_fault("proc_doc", f"{supplier_id}:{r['doc_type']}") == "alter_after_first":          # the file changes between the check and the upload
            seen = c.execute("SELECT count(*) FROM request_log WHERE path=? AND status=200", (f"/suppliers/{supplier_id}/documents/{doc_id}/content",)).fetchone()[0]
            if seen: content = content + b"\n% altered after it was checked\n"
    finally: c.close()
    return Response(content, media_type="application/octet-stream")


@app.get("/suppliers/{supplier_id}/registration")
def get_registration(supplier_id: str, t: str = Depends(tenant)):
    c = connect(PROC_DB)
    try: r = _row(c, supplier_id, t)
    finally: c.close()
    return {"supplier_id": supplier_id, "registration_id": r["registration_id"], "onboarding_status": r["onboarding_status"]}


class Registration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    registration_id: str


class Onboarding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["pending", "in_progress", "registered", "needs_review"]


@app.put("/suppliers/{supplier_id}/registration")
def set_registration(supplier_id: str, body: Registration, t: str = Depends(tenant)):
    fault = take_fault("proc_put", supplier_id)
    if fault == "unavailable": return JSONResponse({"detail": "temporarily unavailable"}, status_code=503)
    if not (body.registration_id.startswith("SREG-") and len(body.registration_id) <= 40): raise HTTPException(422, "invalid registration identifier")
    c = connect(PROC_DB)
    try:
        c.execute("BEGIN IMMEDIATE")
        r = _row(c, supplier_id, t)
        if r["registration_id"] not in (None, body.registration_id):
            c.execute("COMMIT"); raise HTTPException(409, "a different registration identifier is already recorded")
        if r["registration_id"] is None:
            c.execute("UPDATE suppliers SET registration_id=?, onboarding_status='registered' WHERE supplier_id=?", (body.registration_id, supplier_id))
            c.execute("INSERT INTO audit(supplier_id,old,new) VALUES(?,?,?)", (supplier_id, None, body.registration_id))
        c.execute("COMMIT")
    finally: c.close()
    if fault == "lose_response": return JSONResponse({"detail": "gateway timeout"}, status_code=504)
    return {"supplier_id": supplier_id, "registration_id": body.registration_id}


@app.put("/suppliers/{supplier_id}/onboarding")
def set_onboarding(supplier_id: str, body: Onboarding, t: str = Depends(tenant)):
    c = connect(PROC_DB)
    try:
        _row(c, supplier_id, t)
        c.execute("UPDATE suppliers SET onboarding_status=? WHERE supplier_id=?", (body.status, supplier_id))
    finally: c.close()
    return {"supplier_id": supplier_id, "onboarding_status": body.status}
