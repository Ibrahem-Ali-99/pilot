"""Browser tests of the web interface against the running local stack. Synthetic records only; never the showcase.

    python -m pytest tests/browser -q

They are not part of the default test paths: they need the stack with the built interface."""
from __future__ import annotations

import itertools
import os
import pathlib
import re
import sys
import time

import httpx
import pytest
from playwright.sync_api import Page, expect, sync_playwright

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / p) for p in ("scripts", "sandbox/common")]
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(ROOT / ".browsers"))
import owner_eval as O  # noqa: E402
import pilot_deploy as D  # noqa: E402
from supplier_data import synth_supplier  # noqa: E402

APP = f"{D.url('api')}/app/"
HOSTILE = '<img src=x onerror="window.__pwned=1">'
_numbers = itertools.count(8000 + int(time.time()) % 1500)


def password(name: str) -> str:
    return D.env("operator.env")[f"P5_PASSWORD_DEMO_{name.upper()}"]


def new_supplier(until: str = "AWAITING_APPROVAL", **overrides: str) -> str:
    """A fresh synthetic supplier submitted for approval. Returns its identifier once the run is in the given state."""
    n = next(_numbers)
    supplier = {**synth_supplier(n), "tenant": "demo", "approval_status": "approved", **overrides}
    supplier["tax_id"] = f"{supplier['country']}{500000000 + int(time.time()) % 10_000_000 + n}"
    state: dict = {"requests": {}}
    sid = O.submit_supplier(state, supplier, O.documents(supplier, supplier["legal_name"]), "browser test")
    wait_for(state["requests"][sid]["execution_id"], {until})
    return sid


def wait_for(execution_id: str, states: set[str], timeout: float = 240) -> str:
    end = time.time() + timeout
    with O.submitter() as c:
        while time.time() < end:
            state = c.get(f"/v1/executions/{execution_id}").json()["state"]
            if state in states:
                return state
            time.sleep(2)
    raise AssertionError(f"{execution_id} never reached {states}; last state {state}")


@pytest.fixture(scope="module")          # closed with this file: Playwright keeps an event loop that async tests cannot share
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def page(browser):
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    page.set_default_timeout(30_000)
    problems: list[str] = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.on("console", lambda m: m.type == "error" and "Content Security Policy" in m.text and problems.append(m.text))
    yield page
    context.close()
    assert problems == []


def sign_in(page: Page, name: str) -> None:
    page.goto(APP)
    page.get_by_label("User name").fill(f"demo-{name}")
    page.get_by_label("Password", exact=True).fill(password(name))
    page.get_by_role("button", name="Sign in").click()
    expect(page.get_by_role("button", name="Toggle Sidebar")).to_be_visible()


def go(page: Page, name: str) -> None:
    link = page.get_by_role("navigation", name="Main").get_by_role("link", name=re.compile(rf"^{name}( \d+)?$"))     # a count may follow the name
    phone = page.viewport_size["width"] < 768                            # the menu is a panel that opens and closes
    if phone:
        page.get_by_role("button", name="Toggle Sidebar").click()
    link.click()
    if phone:
        expect(link).to_have_count(0)                                    # it closes itself; wait, or the next click hits it on the way out
    expect(page.get_by_role("heading", level=1)).to_have_text(name)


def row(page: Page, record: str):
    return page.get_by_role("row").filter(has_text=record).first


def queued(page: Page, record: str):
    return page.get_by_role("list", name="Requests").get_by_role("button").filter(has_text=record)


def request(page: Page, record: str):
    queued(page, record).click()
    return page.get_by_role("region", name=f"Request {record}")


def test_sign_in_refuses_a_wrong_password_and_keeps_the_token_out_of_the_url_and_local_storage(page):
    page.goto(APP)
    page.get_by_label("User name").fill("demo-oper")
    page.get_by_label("Password", exact=True).fill("not-the-password")
    page.get_by_role("button", name="Sign in").click()
    expect(page.get_by_role("alert")).to_contain_text("wrong")
    sign_in(page, "oper")
    held = page.evaluate("sessionStorage.getItem('pilot.session')")
    assert held and held not in page.url and page.evaluate("localStorage.length") == 0 and page.evaluate("document.cookie") == ""
    page.get_by_role("button", name="Your account").click()
    page.get_by_role("menuitem", name="Sign out").click()
    expect(page.get_by_role("button", name="Sign in")).to_be_visible()
    assert page.evaluate("sessionStorage.length") == 0
    assert httpx.get(f"{D.url('api')}/v1/auth/me", headers={"Authorization": f"Bearer {held}"}).status_code == 401


def test_the_overview_shows_the_numbers_the_server_reports(page):
    sign_in(page, "oper")
    token = page.evaluate("sessionStorage.getItem('pilot.session')")
    stats = httpx.get(f"{D.url('api')}/v1/statistics", headers={"Authorization": f"Bearer {token}"}).json()["workflows"]
    total = sum(w["total"] for w in stats)
    verified = sum(w["states"].get("SUCCEEDED", 0) for w in stats)
    expect(page.locator("a[href='#/runs']").filter(has_text="Verified rate")).to_contain_text(f"{verified} verified")
    expect(page.locator("a[href='#/runs']").filter(has_text="ended without completing")).to_contain_text(str(total))


def test_a_run_started_from_the_new_run_page_is_followed_to_its_end(page):
    sign_in(page, "oper")
    go(page, "New run")
    page.get_by_role("button", name="Start run").first.click()
    expect(page.get_by_role("heading", level=2, name="SRC-7001")).to_be_visible()
    expect(page.get_by_test_id("outcome-state")).to_have_text("Verified", timeout=240_000)
    timeline = page.get_by_test_id("timeline")
    page.get_by_role("button", name="By time").click()
    expect(timeline).to_contain_text("Read the approved customer")
    # Created on the first run after a seed, linked on a later one: both are correct, and each says which it was.
    expect(timeline.locator("li").last).to_contain_text(re.compile("confirmed by reading it back|Nothing was duplicated"))
    expect(page.get_by_text("fetch_customer")).to_have_count(0)          # technical text stays closed until asked for
    timeline.get_by_role("button", name="Technical details").first.click()
    expect(timeline).to_contain_text("fetch_customer")


def decide(page: Page, sid: str, button: str) -> str:
    sign_in(page, "appr")
    go(page, "Approvals")
    sheet = request(page, sid)
    expect(sheet.get_by_role("heading", name="Documents")).to_be_visible()                # record, documents and decision, together
    expect(sheet.get_by_role("heading", name="Record")).to_be_visible()
    documents = sheet.get_by_role("group", name="Documents")
    expect(sheet.get_by_role("document", name="Registration certificate").or_(sheet.locator("pre"))).to_be_visible()
    documents.get_by_role("button", name="Bank letter").click()
    expect(sheet.locator("pre").or_(sheet.get_by_role("img", name="Bank letter"))).to_be_visible()
    sheet.get_by_role("button", name=button, exact=True).click()
    expect(sheet.get_by_role("alert")).to_contain_text("reason")          # no decision without a reason
    sheet.get_by_label("Reason for your decision").fill(f"browser test: {button.lower()}")
    link = sheet.get_by_role("link", name="Open the run").get_attribute("href")
    sheet.get_by_role("button", name=button, exact=True).click()
    sheet.get_by_role("alertdialog").get_by_role("button", name=f"Confirm {'approval' if button == 'Approve' else 'rejection'}").click()
    expect(page.get_by_text(f"{sid} {'approved' if button == 'Approve' else 'rejected'}.")).to_be_visible()
    return link.rsplit("/", 1)[1]


def test_an_approver_approves_and_the_registration_is_verified(page):
    sid = new_supplier()
    run = decide(page, sid, "Approve")
    assert wait_for(run, {"SUCCEEDED", "FAILED", "RECONCILIATION_REQUIRED"}) == "SUCCEEDED"
    page.goto(f"{APP}#/runs/{run}")
    expect(page.get_by_test_id("timeline")).to_contain_text("Approve")
    expect(page.get_by_text("Approved by demo-appr, Approver").first).to_be_visible()


def test_an_approver_rejects_and_the_protected_action_does_not_happen(page):
    sid = new_supplier()
    run = decide(page, sid, "Reject")
    assert wait_for(run, {"SUCCEEDED", "FAILED"}) == "FAILED"
    assert not any(p["status"] == "REGISTERED" for p in O.export(sid[4:])["supplier_portal.profiles"].get(sid, []))
    page.goto(f"{APP}#/runs/{run}")
    expect(page.get_by_test_id("outcome")).to_contain_text("rejected")
    expect(page.get_by_text("Rejected by demo-appr, Approver").first).to_be_visible()
    expect(page.get_by_test_id("outcome-state")).to_have_text("Stopped")   # a rejection is a safe stop, not a failure


def test_an_exception_shows_what_was_written_and_takes_an_allowed_action(page):
    with O.submitter() as c:
        r = c.post("/v1/executions", json={"workflow_id": "sync_fulfillment", "input": {"order_id": "ORD-70037"}, "idempotency_key": f"browser-{time.time()}"})
    assert wait_for(r.json()["id"], {"FAILED", "SUCCEEDED"}) == "FAILED"
    sign_in(page, "oper")
    go(page, "Exceptions")
    page.get_by_role("list", name="Exceptions").get_by_role("button").filter(has_text="ORD-70037").first.click()
    detail = page.get_by_role("region", name="Exception ORD-70037")
    expect(detail).to_contain_text("Nothing was written.")
    detail.get_by_label("Note").fill("browser test")
    detail.get_by_role("button", name="Escalate").click()
    expect(page.get_by_text("ORD-70037: Escalate recorded.")).to_be_visible()


def test_an_auditor_can_read_but_the_interface_and_the_server_refuse_a_decision(page):
    new_supplier()
    sign_in(page, "audit")
    expect(page.get_by_role("navigation", name="Main").get_by_role("link", name="New run")).to_have_count(0)
    page.goto(f"{APP}#/new-run")
    expect(page.get_by_text("Your role does not include this page.")).to_be_visible()
    go(page, "Approvals")
    expect(page.get_by_text("Your role can read this request but cannot decide it.")).to_be_visible()
    expect(page.get_by_role("button", name="Approve", exact=True)).to_have_count(0)
    token = page.evaluate("sessionStorage.getItem('pilot.session')")
    held = {"Authorization": f"Bearer {token}"}
    one = httpx.get(f"{D.url('api')}/v1/inbox/approvals?status=PENDING&limit=1", headers=held).json()["items"][0]
    assert httpx.post(f"{D.url('api')}/v1/approvals/{one['id']}/approve", headers=held, json={"reason": "x"}).status_code == 403


def test_hostile_business_text_is_shown_as_text_and_nothing_runs(page):
    sid = new_supplier(legal_name=f"Acme {HOSTILE}")
    sign_in(page, "appr")
    go(page, "Approvals")
    sheet = request(page, sid)
    expect(sheet).to_contain_text("<img src=x onerror=")
    assert page.locator("main img[src='x']").count() == 0 and page.evaluate("window.__pwned === undefined")
    sheet.get_by_label("Reason for your decision").fill("browser test: clean up")
    sheet.get_by_role("button", name="Reject", exact=True).click()
    sheet.get_by_role("alertdialog").get_by_role("button", name="Confirm rejection").click()
    expect(page.get_by_text(f"{sid} rejected.")).to_be_visible()
    reversed_name = new_supplier(until="FAILED", legal_name="Acme \u202eEvil")           # direction overrides are refused outright
    go(page, "Runs")
    page.get_by_label("Record, exactly").fill(reversed_name)
    page.get_by_role("button", name="Find").click()
    expect(row(page, reversed_name)).to_contain_text("Stopped")


def test_the_interface_can_be_used_from_the_keyboard(page):
    page.goto(APP)
    expect(page.get_by_label("User name")).to_be_focused()                # nothing else comes first
    page.keyboard.type("demo-oper")
    page.keyboard.press("Tab")
    page.keyboard.type(password("oper"))
    page.keyboard.press("Enter")
    expect(page.get_by_role("button", name="Toggle Sidebar")).to_be_visible()
    page.keyboard.press("Tab")
    expect(page.get_by_role("link", name="Skip to content")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator("main")).to_be_focused()


@pytest.mark.parametrize("width", [375])
def test_every_page_fits_a_phone_screen(page, width):
    page.set_viewport_size({"width": width, "height": 800})
    sign_in(page, "oper")
    for name in ("Overview", "Runs", "Approvals", "Exceptions", "Workflows", "New run"):
        go(page, name)
        expect(page.get_by_role("status").filter(has_text="Loading")).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 0, name
    page.goto(f"{APP}#/runs")
    page.get_by_role("row").nth(1).get_by_role("link").click()
    expect(page.get_by_test_id("timeline")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 0, "run"
