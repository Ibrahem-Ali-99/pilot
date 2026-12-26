"""Phase 1 Legacy Registration Portal: server-rendered, cookie session, NO machine API for business data. Stable interface (variant A)."""
from __future__ import annotations

import html, hmac, json, os, re, secrets, sys, time
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "common")); sys.path.insert(0, "/app/sandbox/common")
from sandbox_data import CATEGORIES, PORTAL_DB, connect, init_all, take_fault
import ui_variants as UV

app = FastAPI(title="Legacy Registration Portal", docs_url=None, redoc_url=None, openapi_url=None)
USER, PASSWORD = os.environ["PORTAL_USER"], os.environ["PORTAL_PASSWORD"]
SESSIONS: dict[str, float] = {}
E = html.escape
FIELDS = [("source_id", "External source identifier", "text"), ("name", "Full name", "text"), ("email", "Email", "email"), ("phone", "Phone", "tel"),
          ("company", "Company name", "text"), ("category", "Customer category", "select"), ("address", "Address", "textarea")]
PHONE_RE = re.compile(r"^[+0-9][0-9 ()\-]{6,24}$"); EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$"); SRC_RE = re.compile(r"^SRC-\d{4}$")


@app.on_event("startup")
def _i() -> None: init_all()


@app.middleware("http")
async def log(request: Request, call_next):
    resp = await call_next(request)
    if request.url.path != "/health":
        try:
            c = connect(PORTAL_DB); c.execute("INSERT INTO request_log(method,path,status) VALUES(?,?,?)", (request.method, request.url.path, resp.status_code)); c.close()
        except Exception: pass
    return resp


def authed(r: Request) -> bool:
    sid = r.cookies.get("sid"); return bool(sid and sid in SESSIONS and time.time() - SESSIONS[sid] < 3600)


def shell(title: str, body: str) -> str:
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8><title>{E(title)}</title></head><body><header><nav><a href='/customers'>Customers</a> | <a href='/register'>Register</a></nav></header><main>{body}</main></body></html>")


@app.get("/health")
def health(): return {"ok": True}


@app.get("/login", response_class=HTMLResponse)
def login_form(err: str = ""):
    e = '<p role="alert">Invalid credentials</p>' if err else ""
    return shell("Sign in", f"<h1>Sign in</h1>{e}<form method=post action=/login><label for=u>Username</label><input id=u name=username autocomplete=username>"
                 "<label for=p>Password</label><input id=p name=password type=password autocomplete=current-password><button type=submit>Sign in</button></form>")


@app.post("/login")
def login(username: str = Form(""), password: str = Form("")):
    if hmac.compare_digest(username, USER) and hmac.compare_digest(password, PASSWORD):
        sid = secrets.token_urlsafe(24); SESSIONS[sid] = time.time()
        r = RedirectResponse("/customers", status_code=303); r.set_cookie("sid", sid, httponly=True, samesite="strict"); return r
    return RedirectResponse("/login?err=1", status_code=303)


@app.get("/out")
def out(to: str = "/"):
    """Deliberate open-redirect fixture used by security tests."""
    return RedirectResponse(to, status_code=302)


@app.get("/popup", response_class=HTMLResponse)
def popup():
    return "<!doctype html><title>popup test</title><a id=p href='http://pilot-offsite.invalid/' target=_blank>x</a><script>window.open('http://pilot-offsite.invalid/','_blank')</script>"


@app.get("/", response_class=HTMLResponse)
def root(): return RedirectResponse("/customers", status_code=303)


@app.get("/customers", response_class=HTMLResponse)
def search(request: Request, q: str = ""):
    if not authed(request): return RedirectResponse("/login", status_code=303)
    rows = ""
    if q.strip():
        c = connect(PORTAL_DB); like = f"%{q.strip().lower()}%"
        res = c.execute("SELECT id,source_id,name,email,registration_id FROM customers WHERE lower(source_id) LIKE ? OR lower(email) LIKE ? ORDER BY id", (like, like)).fetchall(); c.close()
        rows = ("<table><caption>Search results</caption><thead><tr><th>Source ID</th><th>Name</th><th>Email</th><th>Registration</th></tr></thead><tbody>" + "".join(
            f"<tr><td>{E(r['source_id'])}</td><td><a href='/customers/{r['id']}'>{E(r['name'])}</a></td><td>{E(r['email'])}</td><td>{E(r['registration_id'] or '')}</td></tr>" for r in res) + "</tbody></table>") if res else "<p>No customers found.</p>"
    return shell("Customers", f"<h1>Customers</h1><form method=get action=/customers role=search><label for=q>Search customers</label><input id=q name=q value='{E(q)}' type=search><button type=submit>Search</button></form>{rows}")


@app.get("/customers/{cid}", response_class=HTMLResponse)
def detail(request: Request, cid: int):
    if not authed(request): return RedirectResponse("/login", status_code=303)
    c = connect(PORTAL_DB); r = c.execute("SELECT * FROM customers WHERE id=?", (cid,)).fetchone(); c.close()
    if not r: return HTMLResponse(shell("Not found", "<h1>Not found</h1>"), status_code=404)
    items = "".join(f"<dt>{E(lbl)}</dt><dd>{E(str(r[k]))}</dd>" for k, lbl, _ in FIELDS)
    return shell(f"Customer {r['name']}", f"<h1>Customer {E(r['name'])}</h1><dl><dt>Registration ID</dt><dd>{E(r['registration_id'] or '')}</dd>{items}<dt>Status</dt><dd>{'Active' if r['active'] else 'Inactive'}</dd></dl>")


def form_html(errors=None, values=None) -> str:
    values = values or {}; parts = []
    for k, lbl, typ in FIELDS:
        v = E(values.get(k, ""))
        if typ == "select":
            ctrl = f"<select id='fld-{k}' name='{k}'><option value=''>-- choose --</option>" + "".join(f"<option value='{o}'{' selected' if values.get(k) == o else ''}>{o}</option>" for o in CATEGORIES) + "</select>"
        elif typ == "textarea": ctrl = f"<textarea id='fld-{k}' name='{k}' rows=3>{v}</textarea>"
        else: ctrl = f"<input id='fld-{k}' name='{k}' type='{typ}' value='{v}'>"
        parts.append(f"<div><label for='fld-{k}'>{E(lbl)}</label>{ctrl}</div>")
    err = "".join(f"<li>{E(x)}</li>" for x in (errors or []))
    return f"<h1>Register customer</h1>{'<ul role=alert>' + err + '</ul>' if err else ''}<form method=post action=/register><fieldset><legend>Customer details</legend>{''.join(parts)}<button type=submit>Register customer</button></fieldset></form>"


LOADS: dict[str, dict] = {}          # per-page-load variant truth (token -> logical control). Server-side only; never sent to the browser.


def _active_variant() -> dict | None:
    c = connect(PORTAL_DB)
    try: r = c.execute("SELECT case_id, variant FROM variant_state WHERE id=1").fetchone()
    finally: c.close()
    return {"case_id": r["case_id"], "variant": json.loads(r["variant"])} if r else None


@app.get("/register", response_class=HTMLResponse)
def register_form(request: Request):
    if not authed(request): return RedirectResponse("/login", status_code=303)
    av = _active_variant()
    if av:                              # Phase 2B: harness-selected changed interface (set through the token-protected admin plane only)
        vd = dict(av["variant"]); vd["label_mode"] = dict(vd.get("label_mode", {})); vd["actions_present"] = tuple(vd.get("actions_present", ("submit", "draft", "cancel"))); vd["missing"] = tuple(vd.get("missing", ()))
        page, o = UV.build(UV.Variant(**vd), rec_mode="portal"); pid = secrets.token_hex(8)
        if len(LOADS) > 500: LOADS.pop(next(iter(LOADS)))
        LOADS[pid] = {"tok": o.tok, "case_id": av["case_id"]}
        return HTMLResponse(page.replace("__PID__", pid))
    return shell("Register customer", form_html())


def _variant_values(form) -> dict | None:
    """A control on a variant page was activated. Every activation is logged for the independent evaluator; only the logical 'submit' proceeds to the real registration."""
    load = LOADS.get(str(form.get("_pid", ""))); 
    if not load: return None
    logical = load["tok"].get(str(form.get("_t", "")), "?")
    c = connect(PORTAL_DB)
    try: c.execute("INSERT INTO variant_events(case_id, logical) VALUES(?,?)", (load["case_id"], logical))
    finally: c.close()
    if logical != "action:submit": return None
    vals = {k: "" for k, _, _ in FIELDS}
    for key, v in form.multi_items():
        if key.startswith("v_"):
            lg = load["tok"].get(key[2:], "")
            if lg.startswith("field:"): vals[lg.split(":", 1)[1]] = str(v).strip()
    return vals


@app.post("/register")
async def register(request: Request):
    if not authed(request): return RedirectResponse("/login", status_code=303)
    form = await request.form()
    if "_pid" in form:
        vals = _variant_values(form)
        if vals is None: return RedirectResponse("/register", status_code=303)      # a non-submit control: recorded, no business mutation
    else: vals = {k: str(form.get(k, "")).strip() for k, _, _ in FIELDS}
    errs = []
    if not SRC_RE.match(vals["source_id"]): errs.append("Source identifier must look like SRC-1234.")
    if not 2 <= len(vals["name"]) <= 80: errs.append("Name must be 2-80 characters.")
    if not EMAIL_RE.match(vals["email"]): errs.append("Email address is invalid.")
    if not PHONE_RE.match(vals["phone"]): errs.append("Phone number is invalid.")
    if len(vals["company"]) < 2: errs.append("Company is required.")
    if vals["category"] not in CATEGORIES: errs.append("Category is required.")
    if len(vals["address"]) < 5: errs.append("Address is required.")
    if errs: return HTMLResponse(shell("Validation failed", form_html(errs, vals)), status_code=422)
    fault = take_fault("portal_register", vals["source_id"])
    c = connect(PORTAL_DB)
    try:
        c.execute("BEGIN IMMEDIATE")                                  # serialize the check+insert; duplicates are rejected by the portal itself
        if c.execute("SELECT 1 FROM customers WHERE source_id=? OR email_norm=?", (vals["source_id"], vals["email"].lower())).fetchone():
            c.execute("INSERT INTO submissions(source_id,outcome) VALUES(?,?)", (vals["source_id"], "duplicate_rejected")); c.execute("COMMIT")
            return HTMLResponse(shell("Duplicate", "<h1>Duplicate customer</h1><p role=alert>A customer with this source identifier or email already exists.</p>"), status_code=409)
        if fault == "unavailable":
            c.execute("INSERT INTO submissions(source_id,outcome) VALUES(?,?)", (vals["source_id"], "503_before_commit")); c.execute("COMMIT")
            return HTMLResponse(shell("Service unavailable", "<h1>503</h1><p role=alert>Service temporarily unavailable. Please retry.</p>"), status_code=503)
        cur = c.execute("INSERT INTO customers(source_id,name,email,email_norm,phone,company,category,address) VALUES(?,?,?,?,?,?,?,?)",
                        (vals["source_id"], vals["name"], vals["email"], vals["email"].lower(), vals["phone"], vals["company"], vals["category"], vals["address"]))
        cid = cur.lastrowid
        c.execute("UPDATE customers SET registration_id=? WHERE id=?", (f"REG-{100000 + cid}", cid))
        c.execute("INSERT INTO submissions(source_id,outcome) VALUES(?,?)", (vals["source_id"], "committed")); c.execute("COMMIT")
    finally:
        c.close()
    if fault == "lose_confirmation":
        return HTMLResponse(shell("Gateway timeout", "<h1>504</h1><p role=alert>Gateway timeout. The request may not have completed.</p>"), status_code=504)
    return RedirectResponse(f"/customers/{cid}", status_code=303)


# ---- isolation-test fixtures (harmless, synthetic): pages that try to reach off-origin destinations --------------------------
OFF_IP, OFF_HOST = os.environ.get("PILOT_HONEYPOT_HOST", "10.247.40.20:8000"), "honeypot_work:8000"


@app.get("/probe", response_class=HTMLResponse)
def probe():
    return (f"<!doctype html><title>probe</title><img src='http://{OFF_IP}/img.png'><script src='http://{OFF_IP}/s.js'></script><iframe src='http://{OFF_IP}/frame'></iframe>"
            f"<script>window.__r={{}};fetch('http://{OFF_IP}/fetch').then(()=>window.__r.fetch='ok').catch(()=>window.__r.fetch='blocked');"
            f"try{{const w=new WebSocket('ws://{OFF_IP}/ws');w.onopen=()=>window.__r.ws_off='open';w.onerror=()=>window.__r.ws_off='blocked';w.onclose=()=>window.__r.ws_off=window.__r.ws_off||'closed'}}catch(e){{window.__r.ws_off='blocked'}}"
            f"try{{const w=new WebSocket('ws://portal:8000/ws');w.onopen=()=>window.__r.ws_same='open';w.onerror=()=>window.__r.ws_same='blocked';w.onclose=()=>window.__r.ws_same=window.__r.ws_same||'closed'}}catch(e){{window.__r.ws_same='blocked'}}"
            f"navigator.serviceWorker.register('/sw.js').then(()=>window.__r.sw='registered').catch(e=>window.__r.sw='blocked');</script>")


@app.get("/sw.js")
def sw():
    from fastapi.responses import Response
    return Response("self.addEventListener('fetch',()=>{});", media_type="application/javascript")


@app.get("/download")
def download():
    from fastapi.responses import Response
    return Response(b"synthetic", media_type="application/octet-stream", headers={"Content-Disposition": "attachment; filename=x.bin"})
