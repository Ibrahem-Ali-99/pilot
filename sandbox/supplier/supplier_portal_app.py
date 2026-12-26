"""Synthetic legacy supplier portal: server-rendered, cookie session, no machine API. Multi-step registration with file upload.
Stored fingerprints are computed from the stored bytes. Faults and interface changes are planned by the privileged harness."""
from __future__ import annotations

import html
import hmac
import os
import re
import secrets
import sys
import time

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "common")); sys.path.insert(0, "/app/sandbox/common")
from sandbox_data import has_fault, take_fault
from supplier_data import DOC_TYPES, REQUIRED_DOCS, SUPPLIER_DB, connect, fingerprint, init_suppliers

app = FastAPI(title="Legacy Supplier Portal", docs_url=None, redoc_url=None, openapi_url=None)
USER, PASSWORD = os.environ["SUP_USER"], os.environ["SUP_PASSWORD"]
SESSIONS: dict[str, float] = {}
E = html.escape
MAX_UPLOAD = 5_000_000
IDENTITY = [("supplier_ref", "Supplier reference"), ("legal_name", "Legal name"), ("trading_name", "Trading name"), ("tax_id", "Tax number"), ("country", "Country")]
CONTACT = [("contact_name", "Contact person"), ("email", "Contact email"), ("phone", "Phone"), ("address", "Business address")]


@app.on_event("startup")
def _i() -> None: init_suppliers()


@app.middleware("http")
async def log(request: Request, call_next):
    resp = await call_next(request)
    if request.url.path != "/health":
        c = connect(SUPPLIER_DB); c.execute("INSERT INTO request_log(method,path,status) VALUES(?,?,?)", (request.method, request.url.path, resp.status_code)); c.close()
    return resp


def authed(r: Request) -> bool:
    sid = r.cookies.get("sup"); return bool(sid and sid in SESSIONS and time.time() - SESSIONS[sid] < 3600)


def shell(title: str, body: str) -> HTMLResponse:
    return HTMLResponse(f"<!doctype html><html lang=en><head><meta charset=utf-8><title>{E(title)}</title></head><body><header><nav><a href='/suppliers'>Suppliers</a> | <a href='/suppliers/new'>New supplier</a></nav></header><main><h1>{E(title)}</h1>{body}</main></body></html>")


def fields(items, values=None, relabel=None) -> str:
    values = values or {}
    return "".join(f"<p><label for={k}>{E((relabel or {}).get(label, label))}</label><input id={k} name={k} value='{E(str(values.get(k, '')), quote=True)}'></p>" for k, label in items)


def login_redirect() -> RedirectResponse:
    return RedirectResponse("/login", status_code=303)


def error(status: int, message: str) -> HTMLResponse:
    return HTMLResponse(f"<!doctype html><title>Error</title><p role=alert>{E(message)}</p>", status_code=status)


def profile(c, pid: int):
    r = c.execute("SELECT * FROM profiles WHERE id=?", (pid,)).fetchone()
    return dict(r) if r else None


def documents(c, pid: int) -> list[dict]:
    return [dict(r) for r in c.execute("SELECT doc_type, filename, size, sha256 FROM documents WHERE profile_id=? ORDER BY doc_type, id", (pid,))]


def doc_table(docs: list[dict], hide_checksum: bool) -> str:
    rows = "".join(f"<tr><td>{E(d['doc_type'])}</td><td>{E(d['filename'])}</td><td>{d['size']}</td><td>{'not available' if hide_checksum else d['sha256']}</td></tr>" for d in docs)
    return f"<table><caption>Documents</caption><thead><tr><th>Type</th><th>File name</th><th>Size</th><th>SHA-256</th></tr></thead><tbody>{rows}</tbody></table>"


def record(p: dict) -> str:
    items = [(label, p[k]) for k, label in IDENTITY] + [(label, p[k]) for k, label in CONTACT] + [("Status", p["status"]), ("Registration ID", p["registration_id"] or "")]
    return "<dl>" + "".join(f"<dt>{E(k)}</dt><dd>{E(str(v))}</dd>" for k, v in items) + "</dl>"


def bump(c, pid: int) -> None:
    c.execute("UPDATE profiles SET revision=revision+1 WHERE id=?", (pid,))


def journal(c, ref: str, action: str, outcome: str) -> None:
    c.execute("INSERT INTO submissions(supplier_ref,action,outcome) VALUES(?,?,?)", (ref, action, outcome))


@app.get("/health")
def health(): return {"ok": True}


@app.get("/login", response_class=HTMLResponse)
def login_form(err: str = ""):
    e = "<p role=alert>Invalid credentials</p>" if err else ""
    return shell("Sign in", f"{e}<form method=post action=/login><label for=u>Username</label><input id=u name=username><label for=p>Password</label><input id=p name=password type=password><button type=submit>Sign in</button></form>")


@app.post("/login")
def login(username: str = Form(""), password: str = Form("")):
    if hmac.compare_digest(username, USER) and hmac.compare_digest(password, PASSWORD):
        sid = secrets.token_urlsafe(24); SESSIONS[sid] = time.time()
        r = RedirectResponse("/suppliers", status_code=303); r.set_cookie("sup", sid, httponly=True, samesite="strict"); return r
    return RedirectResponse("/login?err=1", status_code=303)


@app.get("/suppliers", response_class=HTMLResponse)
def search(request: Request, q: str = ""):
    if not authed(request): return login_redirect()
    if q and take_fault("sup_search", q) == "unavailable": return error(503, "Search is temporarily unavailable")
    rows = ""
    if q:
        c = connect(SUPPLIER_DB)
        for r in c.execute("SELECT id, supplier_ref, legal_name, tax_id, status FROM profiles WHERE supplier_ref=? OR tax_id=? ORDER BY id", (q, q)):
            rows += f"<tr><td><a href='/suppliers/{r['id']}'>{E(r['supplier_ref'])}</a></td><td>{E(r['legal_name'])}</td><td>{E(r['tax_id'])}</td><td>{r['status']}</td></tr>"
        c.close()
    return shell("Suppliers", "<form method=get action=/suppliers><label for=q>Search suppliers</label><input id=q name=q><button type=submit>Search</button></form>"
                              f"<table><thead><tr><th>Reference</th><th>Legal name</th><th>Tax number</th><th>Status</th></tr></thead><tbody>{rows}</tbody></table>")


@app.get("/suppliers/new", response_class=HTMLResponse)
def new_form(request: Request):
    if not authed(request): return login_redirect()
    return shell("New supplier", f"<form method=post action=/suppliers/draft>{fields(IDENTITY)}<button type=submit>Create supplier draft</button></form>")


@app.post("/suppliers/draft")
def create_draft(request: Request, supplier_ref: str = Form(""), legal_name: str = Form(""), trading_name: str = Form(""), tax_id: str = Form(""), country: str = Form("")):
    if not authed(request): return login_redirect()
    if not (re.fullmatch(r"SUP-\d{4}", supplier_ref) and legal_name and tax_id and re.fullmatch(r"[A-Z]{2}", country)): return error(422, "Required information is missing or invalid")
    c = connect(SUPPLIER_DB)
    try:
        if c.execute("SELECT 1 FROM profiles WHERE supplier_ref=?", (supplier_ref,)).fetchone():
            journal(c, supplier_ref, "draft", "duplicate"); return error(409, "A supplier with this reference already exists")
        cur = c.execute("INSERT INTO profiles(supplier_ref,legal_name,trading_name,tax_id,country) VALUES(?,?,?,?,?)", (supplier_ref, legal_name, trading_name, tax_id, country))
        journal(c, supplier_ref, "draft", "created"); pid = cur.lastrowid
    finally: c.close()
    return RedirectResponse(f"/suppliers/{pid}", status_code=303)


@app.get("/suppliers/{pid}", response_class=HTMLResponse)
def detail(request: Request, pid: int):
    if not authed(request): return login_redirect()
    c = connect(SUPPLIER_DB)
    p = profile(c, pid); docs = documents(c, pid) if p else []; c.close()
    if not p: return error(404, "Unknown supplier")
    links = f"<p><a href='/suppliers/{pid}/contact'>Contact details</a> | <a href='/suppliers/{pid}/documents'>Manage documents</a> | <a href='/suppliers/{pid}/review'>Review and submit</a></p>"
    return shell("Supplier record", record(p) + doc_table(docs, has_fault("sup_ui", p["supplier_ref"]) == "no_checksum") + (links if p["status"] == "DRAFT" else ""))


@app.get("/suppliers/{pid}/contact", response_class=HTMLResponse)
def contact_form(request: Request, pid: int):
    if not authed(request): return login_redirect()
    c = connect(SUPPLIER_DB); p = profile(c, pid); c.close()
    if not p or p["status"] != "DRAFT": return error(404, "No editable draft")
    relabel = {"Business address": "Site location"} if has_fault("sup_ui", p["supplier_ref"]) == "relabel_field" else None
    return shell("Contact details", f"<form method=post action=/suppliers/contact><input type=hidden name=pid value={pid}>{fields(CONTACT, p, relabel)}<button type=submit>Save contact details</button></form>")


@app.post("/suppliers/contact")
def save_contact(request: Request, pid: int = Form(...), contact_name: str = Form(""), email: str = Form(""), phone: str = Form(""), address: str = Form("")):
    if not authed(request): return login_redirect()
    if not (contact_name and re.fullmatch(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}", email) and phone and address): return error(422, "Required information is missing or invalid")
    c = connect(SUPPLIER_DB)
    try:
        p = profile(c, pid)
        if not p or p["status"] != "DRAFT": return error(409, "The supplier is not an editable draft")
        c.execute("UPDATE profiles SET contact_name=?, email=?, phone=?, address=?, revision=revision+1 WHERE id=?", (contact_name, email, phone, address, pid))
        journal(c, p["supplier_ref"], "contact", "saved")
    finally: c.close()
    return RedirectResponse(f"/suppliers/{pid}", status_code=303)


@app.get("/suppliers/{pid}/documents", response_class=HTMLResponse)
def documents_page(request: Request, pid: int):
    if not authed(request): return login_redirect()
    c = connect(SUPPLIER_DB); p = profile(c, pid); docs = documents(c, pid) if p else []; c.close()
    if not p or p["status"] != "DRAFT": return error(404, "No editable draft")
    options = "".join(f"<option>{t}</option>" for t in DOC_TYPES)
    form = (f"<form method=post action=/suppliers/documents enctype=multipart/form-data><input type=hidden name=pid value={pid}>"
            f"<p><label for=t>Document type</label><select id=t name=doc_type>{options}</select></p><p><label for=file>Document file</label><input id=file name=file type=file></p>"
            "<button type=submit>Upload document</button></form>")
    return shell("Documents", doc_table(docs, has_fault("sup_ui", p["supplier_ref"]) == "no_checksum") + form + f"<p><a href='/suppliers/{pid}'>Back to the record</a></p>")


@app.post("/suppliers/documents")
async def upload(request: Request, pid: int = Form(...), doc_type: str = Form(""), file: UploadFile = File(...)):
    if not authed(request): return login_redirect()
    content = await file.read(MAX_UPLOAD + 1)
    if doc_type not in DOC_TYPES or not content or len(content) > MAX_UPLOAD: return error(422, "The document was not accepted")
    c = connect(SUPPLIER_DB)
    try:
        p = profile(c, pid)
        if not p or p["status"] != "DRAFT": return error(409, "The supplier is not an editable draft")
        fault = take_fault("sup_upload", f"{p['supplier_ref']}:{doc_type}")
        if fault == "fail": journal(c, p["supplier_ref"], "upload", "failed"); return error(500, "The upload failed")
        if fault == "truncate": content = content[:-7]                                      # the application stored something else than was sent
        c.execute("INSERT INTO documents(profile_id,doc_type,filename,content_type,size,sha256,content) VALUES(?,?,?,?,?,?,?)",
                  (pid, doc_type, os.path.basename(file.filename or "")[:120], file.content_type or "", len(content), fingerprint(content), content))
        bump(c, pid); journal(c, p["supplier_ref"], "upload", "stored")
    finally: c.close()
    if fault == "lose_response": return JSONResponse({"detail": "gateway timeout"}, status_code=504)
    return RedirectResponse(f"/suppliers/{pid}/documents", status_code=303)


@app.get("/suppliers/{pid}/review", response_class=HTMLResponse)
def review(request: Request, pid: int):
    if not authed(request): return login_redirect()
    c = connect(SUPPLIER_DB); p = profile(c, pid); docs = documents(c, pid) if p else []; c.close()
    if not p: return error(404, "Unknown supplier")
    button = "Complete onboarding" if has_fault("sup_ui", p["supplier_ref"]) == "relabel_action" else "Finalize registration"
    return shell("Review", record(p) + doc_table(docs, has_fault("sup_ui", p["supplier_ref"]) == "no_checksum")
                 + f"<form method=post action=/suppliers/finalize><input type=hidden name=pid value={pid}><input type=hidden name=revision value={p['revision']}><button type=submit>{button}</button></form>")


@app.post("/suppliers/finalize")
def finalize(request: Request, pid: int = Form(...), revision: int = Form(...)):
    if not authed(request): return login_redirect()
    c = connect(SUPPLIER_DB)
    try:
        c.execute("BEGIN IMMEDIATE")
        p = profile(c, pid)
        fault = take_fault("sup_finalize", p["supplier_ref"]) if p else None
        if fault == "unavailable": c.execute("COMMIT"); return error(503, "Temporarily unavailable")
        if not p or p["status"] != "DRAFT" or p["revision"] != revision:
            c.execute("COMMIT"); return error(409, "The record changed or is already registered")
        held = {r[0] for r in c.execute("SELECT doc_type FROM documents WHERE profile_id=?", (pid,))}
        if not (p["contact_name"] and set(REQUIRED_DOCS) <= held): c.execute("COMMIT"); return error(422, "The record is incomplete")
        c.execute("UPDATE profiles SET status='REGISTERED', registration_id=?, revision=revision+1 WHERE id=?", (f"SREG-{700000 + pid}", pid))
        journal(c, p["supplier_ref"], "finalize", "registered"); c.execute("COMMIT")
    finally: c.close()
    if fault == "lose_response": return JSONResponse({"detail": "gateway timeout"}, status_code=504)
    return RedirectResponse(f"/suppliers/{pid}", status_code=303)
