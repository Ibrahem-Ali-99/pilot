"""Deterministic Playwright executor. Isolated context per step session, exact-origin guard, no JS escapes, no force-clicks."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
import asyncio
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit

from playwright.async_api import Browser, BrowserContext, Download, Error as PWError, Page, Playwright, TimeoutError as PWTimeout, async_playwright

from pilot import documents
from pilot.workflows.rules import identity_key
from pilot.core.errors import ErrorCategory as EC, PilotError
from pilot.connectors.registry import ConnectorError, get, mapped_commit_preview
from pilot.mappings.semantics import assess
from pilot.integrations.http import ConnectionInfo, secret
from pilot.resolution.models import Outcome
from pilot.resolution.policy import RecoveryContext
from pilot.resolution.resolver import resolve as resolve_target_spec, validate_existing
from pilot.workflows.conditions import resolve
from pilot.workflows.models import (BrowserSessionStep, Locator, OpClick, OpFill, OpLogin, OpLookupCustomer, OpLookupRecord, OpLookupSupplier, OpNavigate, OpObserveSubmitResult, OpRead, OpSelect, OpUploadDocuments, OpWaitFor)

FIELD_LABELS = {"source_id": "External source identifier", "name": "Full name", "email": "Email", "phone": "Phone", "company": "Company name", "category": "Customer category", "address": "Address"}
CHROMIUM_ARGS = ["--disable-extensions", "--disable-background-networking", "--disable-component-update", "--disable-sync", "--disable-dev-shm-usage", "--disable-features=Translate,MediaRouter",
                 "--mute-audio", "--no-first-run", "--no-default-browser-check", "--disable-breakpad"]


def origin_of(url: str) -> str | None:
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname: return None
    port = p.port or (443 if p.scheme == "https" else 80)
    return f"{p.scheme}://{p.hostname.lower()}:{port}"


@dataclass
class Guard:
    allowed: set[str]
    violations: list[dict] = field(default_factory=list)

    def ok(self, url: str) -> bool:
        o = origin_of(url)
        return o is not None and o in self.allowed

    def deny(self, kind: str, url: str) -> None:
        self.violations.append({"kind": kind, "origin": origin_of(url) or urlsplit(url).scheme + ":", "n": len(self.violations) + 1})


def chromium_sandbox_enabled() -> bool:
    """Phase 2: renderer sandbox is ON when PILOT_CHROMIUM_SANDBOX=1 (compose supplies the seccomp profile that permits it). Default OFF outside the container."""
    return os.environ.get("PILOT_CHROMIUM_SANDBOX", "0") == "1"


class BrowserRuntime:
    """One Chromium process per worker; each step session gets its own incognito-like context and temp dir."""
    def __init__(self, *, extra_args: list[str] | None = None, headless: bool = True):
        self._pw: Playwright | None = None
        self._browser: Browser | None = None
        self._lock = asyncio.Lock()
        self.extra_args, self.headless = extra_args or [], headless
        self.crashes = 0
        self.hook: Any = None          # optional async (point, step_id) callback; only set by test harness configuration

    async def start(self, allowed_hosts: set[str]) -> None:
        self._pw = await async_playwright().start()
        hr = "MAP * ~NOTFOUND, " + ", ".join(f"EXCLUDE {h}" for h in sorted(allowed_hosts))        # DNS-level restriction in the renderer
        self._browser = await self._pw.chromium.launch(headless=self.headless, args=CHROMIUM_ARGS + [f"--host-resolver-rules={hr}"] + self.extra_args, chromium_sandbox=chromium_sandbox_enabled())

    async def ensure(self, allowed_hosts: set[str]) -> Browser:
        async with self._lock:
            if self._browser is None or not self._browser.is_connected():
                if self._browser is not None: self.crashes += 1
                if self._pw is None: self._pw = await async_playwright().start()
                hr = "MAP * ~NOTFOUND, " + ", ".join(f"EXCLUDE {h}" for h in sorted(allowed_hosts))
                self._browser = await self._pw.chromium.launch(headless=self.headless, args=CHROMIUM_ARGS + [f"--host-resolver-rules={hr}"] + self.extra_args, chromium_sandbox=chromium_sandbox_enabled())
            return self._browser

    async def close(self) -> None:
        try:
            if self._browser: await self._browser.close()
            if self._pw: await self._pw.stop()
        except Exception: pass


class Session:
    def __init__(self, ctx: BrowserContext, page: Page, guard: Guard, tmp: str, conn: ConnectionInfo, timeout_s: float):
        self.ctx, self.page, self.guard, self.tmp, self.conn, self.timeout_s = ctx, page, guard, tmp, conn, timeout_s
        self.commit_attempted = False
        self.mapped_preview: list[dict] = []
        self.filled: dict[str, str] = {}
        self.authorize: Callable[[list[dict]], Awaitable[None]] | None = None
        self.last_commit: dict | None = None
        self.store: dict[str, Any] = {}
        self.popups = 0
        self.ws_blocked = 0
        self.step_id = ""
        self.hook: Any = None
        self.recovery: RecoveryContext | None = None
        self.fetch: Callable[[Any, dict], Awaitable[bytes]] | None = None      # verified document bytes from the source connection


async def open_session(rt: BrowserRuntime, conn: ConnectionInfo, timeout_s: float, allowed_hosts: set[str]) -> Session:
    try:
        browser = await rt.ensure(allowed_hosts)
        tmp = tempfile.mkdtemp(prefix="pilot-ctx-")
        ctx = await browser.new_context(service_workers="block", accept_downloads=False, viewport={"width": 1280, "height": 800}, locale="en-GB", timezone_id="UTC",
                                        permissions=[], java_script_enabled=True, ignore_https_errors=False, bypass_csp=False, offline=False)
    except PWError as e:
        raise PilotError(EC.BROWSER_CRASH, f"browser unavailable: {str(e)[:80]}") from None
    allowed = origin_of(conn.base_origin)
    if allowed is None: raise PilotError(EC.POLICY_BLOCKED, f"connection {conn.name} has no http(s) origin")
    guard = Guard({allowed})
    ctx.set_default_timeout(min(timeout_s, 15) * 1000); ctx.set_default_navigation_timeout(min(timeout_s, 20) * 1000)

    async def handler(route):
        url = route.request.url
        if not guard.ok(url):
            guard.deny("request_blocked", url); await route.abort("blockedbyclient"); return
        try:
            resp = await route.fetch(max_redirects=0, timeout=min(timeout_s, 20) * 1000)
        except PWError:
            await route.abort("failed"); return
        if 300 <= resp.status < 400:
            loc = resp.headers.get("location")
            if loc and not guard.ok(urljoin(url, loc)):
                guard.deny("redirect_blocked", urljoin(url, loc)); await route.abort("blockedbyclient"); return
        await route.fulfill(response=resp)

    await ctx.route("**/*", handler)
    page = await ctx.new_page()
    s = Session(ctx, page, guard, tmp, conn, timeout_s)

    async def on_ws(ws):
        s.ws_blocked += 1; guard.deny("websocket_blocked", ws.url); await ws.close(code=1008, reason="blocked")
    await ctx.route_web_socket("**/*", on_ws)

    def on_page(p: Page):
        if p is not page:
            s.popups += 1; guard.deny("popup_closed", p.url or "about:blank")
            asyncio.ensure_future(p.close())
    ctx.on("page", on_page)
    def on_download(d: Download):
        guard.deny("download_blocked", d.url); asyncio.ensure_future(d.cancel())
    page.on("download", on_download)
    page.on("filechooser", lambda fc: guard.deny("filechooser_ignored", page.url))
    return s


async def close_session(s: Session) -> None:
    try: await s.ctx.close()
    except Exception: pass
    shutil.rmtree(s.tmp, ignore_errors=True)


# ---------------------------------------------------------------------------------------------------------------------------
def _loc(page: Page, t: Locator):
    if t.by == "label": return page.get_by_label(t.name, exact=t.exact)
    if t.by == "role": return page.get_by_role(t.role or "button", name=t.name, exact=t.exact)
    return page.get_by_text(t.name, exact=t.exact)


async def resolve_unique(page: Page, t: Locator):
    """Exact uniqueness: abstain unless exactly one visible, enabled match."""
    loc = _loc(page, t)
    n = await loc.count()
    if n != 1: raise PilotError(EC.TARGET_NOT_RESOLVED, f"locator {t.by}:{t.name!r} matched {n} elements", mutation_possible=False)
    if not await loc.is_visible(): raise PilotError(EC.TARGET_NOT_RESOLVED, f"locator {t.by}:{t.name!r} not visible")
    return loc


async def resolve_for(s: Session, t: Locator, action: str):
    """T1 exact unique locator; on failure and only if the locator carries a TargetSpec and recovery is enabled, bounded recovery (T2/T3 + independent validator)."""
    rc = s.recovery
    try:
        loc = await resolve_unique(s.page, t)
        if rc is not None and t.spec is not None and rc.policy.mode != "off" and rc.policy.validate_t1:
            dec = await validate_existing(s.page, t.spec, rc, loc)
            if dec.outcome != Outcome.RESOLVED:
                raise PilotError(EC.TARGET_NOT_RESOLVED, f"exact locator hit failed validation: {dec.reason[:100]}", mutation_possible=False, details={"recovery": dec.trace.model_dump(mode="json")})
        return loc
    except PilotError as e:
        if rc is None or t.spec is None or rc.policy.mode == "off" or e.category != EC.TARGET_NOT_RESOLVED: raise
        rc.op_index += 1
        dec = await resolve_target_spec(s.page, t.spec, rc)
        if dec.outcome != Outcome.RESOLVED:
            raise PilotError(EC.TARGET_NOT_RESOLVED, f"recovery {dec.outcome.value}: {dec.reason[:100]}", mutation_possible=False, details={"recovery": dec.trace.model_dump(mode="json")}) from None
        return s.page.locator(f'[data-pilot-c="{dec.cid}"]')


def _u(s: Session, path: str) -> str: return s.conn.base_origin + path


async def op_navigate(s: Session, op: OpNavigate):
    r = await s.page.goto(_u(s, op.path), wait_until="domcontentloaded")
    if r is None or r.status >= 500: raise PilotError(EC.TRANSIENT, f"navigate status {getattr(r, 'status', None)}")


async def op_login(s: Session, op: OpLogin):
    await s.page.goto(_u(s, op.path), wait_until="domcontentloaded")
    await (await resolve_unique(s.page, Locator(by="label", name=op.username_label))).fill(secret(op.username_secret))
    await (await resolve_unique(s.page, Locator(by="label", name=op.password_label))).fill(secret(op.password_secret))
    await (await resolve_unique(s.page, Locator(by="role", role="button", name=op.submit_name))).click()
    await s.page.wait_for_url(re.compile(".*" + re.escape(op.success_path) + "$"), timeout=10000)
    if "/login" in s.page.url: raise PilotError(EC.AUTHENTICATION, "login rejected")


async def op_fill(s: Session, op: OpFill, ctx: dict):
    v = str(resolve(op.value, ctx)); loc = await resolve_for(s, op.target, "fill")
    await loc.fill(v)
    if op.target.spec is not None: s.filled[(op.target.spec.purpose or '')[:60]] = v
    if (await loc.input_value()) != v: raise PilotError(EC.INVALID_RESPONSE, f"field {op.target.name!r} did not retain value")


async def op_select(s: Session, op: OpSelect, ctx: dict):
    v = str(resolve(op.value, ctx)); loc = await resolve_for(s, op.target, "select")
    if op.target.spec is not None: s.filled[(op.target.spec.purpose or '')[:60]] = v
    await loc.select_option(label=v)
    if (await loc.evaluate("e => e.selectedOptions[0] ? e.selectedOptions[0].label : ''")) != v: raise PilotError(EC.INVALID_RESPONSE, "select did not retain value")


async def op_click(s: Session, op: OpClick):
    loc = await resolve_for(s, op.target, "click")
    if not op.commits:
        await loc.click(); return
    if s.recovery is not None:                      # a confirmed mapping can still be wrong: submit only where the result is independently verifiable
        try: s.mapped_preview = mapped_commit_preview(s.conn.connector, s.recovery.traces)
        except ConnectorError as e: raise PilotError(EC.POLICY_BLOCKED, str(e), mutation_possible=False) from e
        for p in s.mapped_preview:
            p["value"] = s.filled.get(p["field"], "")
            verdict, why = assess(str(p["field"]), str(p["control"]))
            if verdict == "conflict": raise PilotError(EC.POLICY_BLOCKED, f"mapped control {p['control']!r} contradicts {p['field']!r}: {why}", mutation_possible=False)
            p["assessment"] = verdict
    if s.recovery is not None:                                              # controls the resolver chose by itself get the same label check
        for t in s.recovery.traces:
            if t.get("outcome") != Outcome.RESOLVED.value or not t.get("chosen") or (t.get("mapping") and not t["mapping"].get("failure")): continue
            verdict, why = assess(str(t["target"]), str(t["chosen"]))
            if verdict == "conflict": raise PilotError(EC.POLICY_BLOCKED, f"recovered control {t['chosen']!r} contradicts {t['target']!r}: {why}", mutation_possible=False)
            if verdict == "ambiguous":
                s.mapped_preview.append({"field": t["target"], "control": t["chosen"], "mapping_id": None, "mapping_version": None, "value": s.filled.get(t["target"], ""), "assessment": verdict})
    if s.authorize is not None: await s.authorize(s.mapped_preview)        # last gate: raises unless this exact submission is allowed
    elif s.mapped_preview: raise PilotError(EC.POLICY_BLOCKED, "a submission through an operator mapping needs an approval", mutation_possible=False)
    s.commit_attempted = True                       # from here on, any failure may follow a committed mutation
    try:
        async with s.page.expect_response(lambda r: r.request.method == "POST" and urlsplit(r.url).path == op.commit_path, timeout=min(s.timeout_s, 25) * 1000) as ri:
            await loc.click(no_wait_after=False)
        resp = await ri.value
        s.last_commit = {"post_status": resp.status}
        if s.hook: await s.hook("after_click", s.step_id)
        await s.page.wait_for_load_state("domcontentloaded", timeout=10000)
    except (PWTimeout, PWError) as e:
        s.last_commit = {"post_status": None, "error": type(e).__name__}


async def op_wait_for(s: Session, op: OpWaitFor):
    if op.kind == "button_present":                             # a read-only preflight: exactly one such button, else abstain (never retried as transient)
        await resolve_unique(s.page, Locator(by="role", role="button", name=op.pattern))
        return
    try:
        if op.kind == "url_matches": await s.page.wait_for_url(re.compile(op.pattern))
        elif op.kind == "element_visible": await s.page.locator(op.pattern).first.wait_for(state="visible")
        else: await s.page.get_by_text(op.pattern).first.wait_for(state="visible")
    except PWTimeout:
        raise PilotError(EC.TRANSIENT, f"expected condition {op.kind} not met") from None


async def _dl(page: Page) -> dict:
    """Read the detail page <dl> into {label: value}."""
    return await page.evaluate("() => { const o={}; document.querySelectorAll('dl dt').forEach(dt => { const dd = dt.nextElementSibling; if (dd) o[dt.textContent.trim()] = dd.textContent.trim(); }); return o; }")


async def op_lookup_customer(s: Session, op: OpLookupCustomer, ctx: dict) -> dict:
    sid, email = str(resolve(op.source_id, ctx)), str(resolve(op.email, ctx)).lower()
    expected = {k: str(resolve(v, ctx)).strip() for k, v in op.expected.items()}
    await s.page.goto(_u(s, "/customers"), wait_until="domcontentloaded")
    rows_all: dict[str, dict] = {}
    for q in (sid, email):
        box = await resolve_unique(s.page, Locator(by="label", name="Search customers"))
        await box.fill(q)
        await (await resolve_unique(s.page, Locator(by="role", role="button", name="Search"))).click()
        await s.page.wait_for_load_state("domcontentloaded")
        rows = await s.page.evaluate("() => [...document.querySelectorAll('table tbody tr')].map(tr => { const td=[...tr.children]; const a=tr.querySelector('a'); return {source_id: td[0].textContent.trim(), name: td[1].textContent.trim(), email: td[2].textContent.trim().toLowerCase(), registration_id: td[3].textContent.trim(), href: a ? a.getAttribute('href') : null}; })")
        for r in rows:
            if r["source_id"] == sid or r["email"] == email: rows_all[r["href"] or r["source_id"]] = r
        await s.page.goto(_u(s, "/customers"), wait_until="domcontentloaded")
    hits = list(rows_all.values())
    if not hits: return {"status": "absent", "matches": 0}
    if len(hits) > 1: return {"status": "ambiguous", "matches": len(hits)}
    h = hits[0]
    if h["source_id"] != sid or h["email"] != email:
        return {"status": "conflict", "matches": 1, "diff": ["source_id" if h["source_id"] != sid else "email"], "registration_id": h["registration_id"]}
    await s.page.goto(_u(s, h["href"]), wait_until="domcontentloaded")
    dl = await _dl(s.page)
    rec = {k: dl.get(lbl, "") for k, lbl in FIELD_LABELS.items()}
    diff = [k for k, v in expected.items() if rec.get(k, "").strip() != v]
    reg = dl.get("Registration ID", "")
    return {"status": "match" if not diff else "conflict", "matches": 1, "diff": diff, "registration_id": reg, "active": dl.get("Status") == "Active"}


async def op_lookup_record(s: Session, op: OpLookupRecord, ctx: dict) -> dict:
    key = str(resolve(op.key, ctx))
    await s.page.goto(_u(s, op.search_path), wait_until="domcontentloaded")
    await (await resolve_unique(s.page, Locator(by="label", name=op.search_label))).fill(key)
    await (await resolve_unique(s.page, Locator(by="role", role="button", name="Search"))).click()
    await s.page.wait_for_load_state("domcontentloaded")
    links = await s.page.evaluate("() => [...document.querySelectorAll('table tbody tr')].map(tr => { const a = tr.querySelector('a'); return {key: a ? a.textContent.trim() : '', href: a ? a.getAttribute('href') : null}; })")
    hits = [x for x in links if x["key"] == key and x["href"]]
    if not hits: return {"status": "absent", "matches": 0}
    if len(hits) > 1: return {"status": "ambiguous", "matches": len(hits)}
    r = await s.page.goto(_u(s, hits[0]["href"]), wait_until="domcontentloaded")
    if r is None or r.status >= 500: raise PilotError(EC.TRANSIENT, f"record page status {getattr(r, 'status', None)}")
    dl = await _dl(s.page)
    gone = [label for label in op.fields.values() if label not in dl]
    if gone: raise PilotError(EC.TARGET_NOT_RESOLVED, f"record page does not show expected fields {gone}", mutation_possible=False)     # changed interface: stop, do not guess
    record = {name: dl[label] for name, label in op.fields.items()}
    if record.get(op.key_field) != key: raise PilotError(EC.CONFLICT, "record page shows a different business key", mutation_possible=False)
    rows = await s.page.evaluate("""() => { const t = [...document.querySelectorAll('table')].find(t => t.caption && t.caption.textContent.trim() === 'Lines');
        if (!t) return null; const head = [...t.querySelectorAll('thead th')].map(x => x.textContent.trim());
        return [...t.querySelectorAll('tbody tr')].map(tr => Object.fromEntries([...tr.children].map((td, i) => [head[i], td.textContent.trim()]))); }""")
    if rows is None or any("SKU" not in r or not str(r.get("Quantity", "")).isdigit() for r in rows):
        raise PilotError(EC.TARGET_NOT_RESOLVED, "line table is missing or not in the expected form", mutation_possible=False)
    return {"status": "found", "matches": 1, "record": record, "lines": [{"sku": r["SKU"], "qty": int(r["Quantity"])} for r in rows]}


async def _goto_ok(s: Session, path: str) -> None:
    r = await s.page.goto(_u(s, path), wait_until="domcontentloaded")
    if r is None or r.status >= 500: raise PilotError(EC.TRANSIENT, f"page status {getattr(r, 'status', None)}")


async def _held(page: Page) -> list[dict]:
    """The record's attached documents as shown: type and fingerprint."""
    rows = await page.evaluate("""() => { const t = [...document.querySelectorAll('table')].find(t => t.caption && t.caption.textContent.trim() === 'Documents');
        if (!t) return null; const head = [...t.querySelectorAll('thead th')].map(x => x.textContent.trim());
        return [...t.querySelectorAll('tbody tr')].map(tr => Object.fromEntries([...tr.children].map((td, i) => [head[i], td.textContent.trim()]))); }""")
    if rows is None or any("Type" not in r or "SHA-256" not in r for r in rows):
        raise PilotError(EC.TARGET_NOT_RESOLVED, "the document table is missing or not in the expected form", mutation_possible=False)
    return sorted(({"doc_type": r["Type"], "sha256": r["SHA-256"]} for r in rows), key=lambda d: (d["doc_type"], d["sha256"]))


SUPPLIER_LABELS = {"supplier_ref": "Supplier reference", "legal_name": "Legal name", "trading_name": "Trading name", "tax_id": "Tax number", "country": "Country",
                   "contact_name": "Contact person", "email": "Contact email", "phone": "Phone", "address": "Business address"}


def profile_state(status: str) -> str:
    return {"REGISTERED": "registered", "DRAFT": "draft"}.get(status, "unrecognized")


async def op_lookup_supplier(s: Session, op: OpLookupSupplier, ctx: dict) -> dict:
    ref, tax = str(resolve(op.supplier, ctx)), str(resolve(op.tax_id, ctx))
    country = str(resolve(op.identity["country"], ctx))
    key = identity_key(tax, country)
    hits: dict[str, str] = {}
    for q in dict.fromkeys((ref, tax, key.split(":", 1)[1])):      # the source spelling and the bare one
        await _goto_ok(s, "/suppliers")
        await (await resolve_unique(s.page, Locator(by="label", name="Search suppliers"))).fill(q)
        button = await resolve_unique(s.page, Locator(by="role", role="button", name="Search"))
        async with s.page.expect_navigation(wait_until="domcontentloaded") as nav: await button.click()
        r = await nav.value
        if r is None or r.status >= 500: raise PilotError(EC.TRANSIENT, f"search status {getattr(r, 'status', None)}")
        for row in await s.page.evaluate("() => [...document.querySelectorAll('table tbody tr')].map(tr => { const a = tr.querySelector('a'); const td = [...tr.children].map(x => x.textContent.trim()); return {ref: td[0], tax: td[2], href: a ? a.getAttribute('href') : null}; })"):
            if row["href"] and (row["ref"] == ref or identity_key(row["tax"], country) == key): hits[row["href"]] = row["ref"]
    blank = {"matches": len(hits), "profile": "none", "contact": "empty", "documents": "incomplete", "registration_id": "", "held": []}
    if not hits: return {"status": "absent", **blank}
    if len(hits) > 1: return {"status": "ambiguous", **blank}
    (href, shown_ref), = hits.items()
    if shown_ref != ref: return {"status": "conflict", **blank, "diff": ["supplier_ref"]}
    await _goto_ok(s, href)
    dl = await _dl(s.page)
    gone = [label for label in [*SUPPLIER_LABELS.values(), "Status", "Registration ID"] if label not in dl]
    if gone: raise PilotError(EC.TARGET_NOT_RESOLVED, f"record page does not show expected fields {gone}", mutation_possible=False)
    want = lambda values: {k: str(resolve(v, ctx)).strip() for k, v in values.items()}
    identity, contact = want(op.identity), want(op.contact)
    diff = [k for k, v in identity.items() if dl[SUPPLIER_LABELS[k]] != v]
    shown = {k: dl[SUPPLIER_LABELS[k]] for k in contact}
    state = "empty" if not any(shown.values()) else "complete" if shown == contact else "different"
    held = await _held(s.page)
    return {"status": "conflict" if diff or dl["Supplier reference"] != ref else "match", "matches": 1, "diff": diff, "profile": profile_state(dl["Status"]),
            "contact": state, "documents": documents.compare(resolve(op.documents, ctx), held), "registration_id": dl["Registration ID"], "held": held}


async def op_upload_documents(s: Session, op: OpUploadDocuments, ctx: dict, upload_path: str) -> dict:
    """Upload only what the open record does not hold. All bytes are fetched and checked before the first upload; a result the page
    cannot prove (bad status, missing row, other fingerprint) is an uncertain outcome, never a success."""
    manifest = resolve(op.documents, ctx)
    if s.fetch is None: raise PilotError(EC.POLICY_BLOCKED, "no document source is available to this step", mutation_possible=False)
    await (await resolve_unique(s.page, Locator(by="role", role="link", name="Manage documents"))).click()
    await s.page.wait_for_load_state("domcontentloaded")
    await resolve_unique(s.page, Locator(by="label", name="Document file"))
    held = await _held(s.page)
    state = documents.compare(manifest, held)
    if state in ("conflict", "unverifiable"): raise PilotError(EC.CONFLICT, f"the record already holds documents that are {state}", mutation_possible=False)
    have = {h["doc_type"] for h in held}
    todo = [(d, await s.fetch(op, d)) for d in manifest if d["doc_type"] not in have]
    for doc, data in todo:
        await (await resolve_unique(s.page, Locator(by="label", name="Document type"))).select_option(label=doc["doc_type"])
        await (await resolve_unique(s.page, Locator(by="label", name="Document file"))).set_input_files(files=[{"name": documents.upload_name(doc), "mimeType": doc["content_type"], "buffer": data}])
        button = await resolve_unique(s.page, Locator(by="role", role="button", name="Upload document"))
        if await button.evaluate("b => b.form ? b.form.getAttribute('action') : null") != upload_path:
            raise PilotError(EC.POLICY_BLOCKED, "the upload form does not post to the declared path", mutation_possible=False)
        s.commit_attempted = True
        async with s.page.expect_navigation(wait_until="domcontentloaded", timeout=min(s.timeout_s, 25) * 1000) as nav: await button.click()
        r = await nav.value
        if s.hook: await s.hook("after_click", s.step_id)
        if r is None or r.status != 200: raise PilotError(EC.UNCERTAIN_OUTCOME, f"upload outcome unknown (status {getattr(r, 'status', None)})", mutation_possible=True)
        if {"doc_type": doc["doc_type"], "sha256": doc["sha256"]} not in await _held(s.page):
            raise PilotError(EC.UNCERTAIN_OUTCOME, f"the portal does not show the uploaded {doc['doc_type']} with its fingerprint", mutation_possible=True)
    return {"uploaded": [d["doc_type"] for d, _ in todo], "already_present": sorted(have)}


async def op_observe_submit(s: Session, op: OpObserveSubmitResult) -> dict:
    lc = s.last_commit
    if lc is None: raise PilotError(EC.INTERNAL, "no commit to observe")
    st = lc.get("post_status")
    url_ok = re.search(op.success_url_pattern, urlsplit(s.page.url).path or "") is not None
    if st is None:
        return {"classification": "unknown", "post_status": None}
    if st in (200, 303, 302) and url_ok:
        dl = await _dl(s.page)
        return {"classification": "success", "post_status": st, "registration_id": dl.get("Registration ID", ""), "record": dl}
    if st == 422: return {"classification": "validation", "post_status": st}
    if st == 409: return {"classification": "duplicate", "post_status": st}
    if st in (502, 503): return {"classification": "transient", "post_status": st}
    return {"classification": "unknown", "post_status": st}


async def run_session(rt: BrowserRuntime, conn: ConnectionInfo, step: BrowserSessionStep, ctx: dict, allowed_hosts: set[str], recovery: RecoveryContext | None = None,
                      authorize: Callable[[list[dict]], Awaitable[None]] | None = None, fetch: Callable[[Any, dict], Awaitable[bytes]] | None = None) -> dict:
    """Runs a browser session step. Raises PilotError with mutation_possible set from whether a committing click was attempted."""
    s = await open_session(rt, conn, step.timeout.step_timeout_s, allowed_hosts)
    s.step_id, s.hook = step.id, rt.hook
    s.recovery, s.authorize, s.fetch = recovery, authorize, fetch
    if recovery is not None: recovery.siblings = [o.target.spec for o in step.actions if hasattr(o, "target") and getattr(o.target, "spec", None) is not None]
    out: dict[str, Any] = {}
    try:
        for op in step.actions:
            if isinstance(op, OpNavigate): await op_navigate(s, op)
            elif isinstance(op, OpLogin): await op_login(s, op)
            elif isinstance(op, OpFill): await op_fill(s, op, ctx)
            elif isinstance(op, OpSelect): await op_select(s, op, ctx)
            elif isinstance(op, OpClick): await op_click(s, op)
            elif isinstance(op, OpWaitFor): await op_wait_for(s, op)
            elif isinstance(op, OpRead):
                out[op.store_as] = await (await resolve_unique(s.page, op.target)).inner_text()
            elif isinstance(op, OpLookupCustomer): out[op.store_as] = await op_lookup_customer(s, op, ctx)
            elif isinstance(op, OpLookupRecord): out[op.store_as] = await op_lookup_record(s, op, ctx)
            elif isinstance(op, OpLookupSupplier):
                seen = out[op.store_as] = await op_lookup_supplier(s, op, ctx)
                if unmet := [k for k, v in op.require.items() if seen.get(k) != v]:
                    raise PilotError(EC.CONFLICT, f"the record is not in the required state: {', '.join(unmet)}", mutation_possible=False)
            elif isinstance(op, OpUploadDocuments): out["_upload"] = await op_upload_documents(s, op, ctx, get(conn.connector).upload_path or "")
            elif isinstance(op, OpObserveSubmitResult):
                res = await op_observe_submit(s, op); out[op.store_as] = res
                c = res["classification"]
                if c == "validation": raise PilotError(EC.REJECTED, "portal rejected the submission (validation)", mutation_possible=False)
                if c == "duplicate": raise PilotError(EC.CONFLICT, "portal reports a duplicate", mutation_possible=True)       # state must be read back
                if c in ("transient", "unknown"): raise PilotError(EC.UNCERTAIN_OUTCOME, f"submission outcome {c}", mutation_possible=True)
        if s.guard.violations: out["_guard_violations"] = list(s.guard.violations)
        if recovery is not None and recovery.traces: out["_recovery"] = list(recovery.traces)
        if s.mapped_preview: out["_mapped_preview"] = s.mapped_preview
        return out
    except PilotError as e:
        e.mutation_possible = e.mutation_possible or (s.commit_attempted and e.category not in (EC.REJECTED,))
        if s.guard.violations: e.details["guard_violations"] = list(s.guard.violations)
        if recovery is not None and recovery.traces: e.details["recovery_traces"] = list(recovery.traces)
        raise
    except PWTimeout as e:
        raise PilotError(EC.UNCERTAIN_OUTCOME if s.commit_attempted else EC.TRANSIENT, f"timeout: {str(e)[:80]}", mutation_possible=s.commit_attempted) from None
    except PWError as e:
        msg = str(e)
        crash = "closed" in msg.lower() or "crash" in msg.lower() or "disconnected" in msg.lower()
        raise PilotError(EC.BROWSER_CRASH if crash else (EC.UNCERTAIN_OUTCOME if s.commit_attempted else EC.TRANSIENT), msg[:100], mutation_possible=s.commit_attempted) from None
    finally:
        await close_session(s)
