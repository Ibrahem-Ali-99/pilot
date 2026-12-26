"""Takes screenshots of every page from a running installation. Nothing is mocked or edited, and nothing is changed.

  python scripts/pilot_screenshots.py             the README pictures, into docs/screenshots
  python scripts/pilot_screenshots.py --review    every page for every role, dark and light, desktop and phone, into docs/review

Set PILOT_PROJECT=pilot_show to picture the showcase installation. A visible page that says "demo", "synthetic",
"sandbox", "simulated" or "test", overflows sideways or logs an error fails the run."""
from __future__ import annotations

import os
import pathlib
import re
import sys

from playwright.sync_api import Browser, Page, expect, sync_playwright

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts")]
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(ROOT / ".browsers"))
import pilot_deploy as D  # noqa: E402

APP = f"{D.url('api')}/app/"
BANNED = re.compile(r"\b(demo|synthetic|sandbox|simulated|test)\b", re.IGNORECASE)
PROBLEMS: list[str] = []


def sign_in(page: Page, who: str) -> None:
    page.goto(APP)
    page.get_by_label("User name").fill(who)
    page.get_by_label("Password", exact=True).fill(D.env("operator.env")[f"PILOT_PASSWORD_{who.upper()}"])
    page.get_by_role("button", name="Sign in").click()
    expect(page.get_by_role("button", name="Your account")).to_be_visible()


def open_page(browser: Browser, width: int, height: int, who: str | None, theme: str = "dark") -> Page:
    context = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce")
    if theme == "light":
        context.add_init_script("if (location.protocol.startsWith('http')) localStorage.setItem('theme','light')")
    page = context.new_page()
    page.set_default_timeout(30_000)
    page.on("console", lambda m: m.type == "error" and PROBLEMS.append(f"{who} console: {m.text}"))
    page.on("pageerror", lambda e: PROBLEMS.append(f"{who} error: {e}"))
    if who:
        sign_in(page, who)
    else:
        page.goto(APP)
        expect(page.get_by_role("button", name="Sign in")).to_be_visible()
    return page


def check(page: Page, name: str) -> None:
    expect(page.get_by_role("status", name="Loading")).to_have_count(0)
    page.wait_for_timeout(700)
    seen = page.inner_text("body") + " " + " ".join(page.eval_on_selector_all("[alt],[title],[placeholder],[aria-label]",
                                                                               "els => els.map(e => ['alt','title','placeholder','aria-label'].map(a => e.getAttribute(a) || '').join(' '))"))
    if found := sorted({m.group(0).lower() for m in BANNED.finditer(seen)}):
        PROBLEMS.append(f"{name}: visible words {found}")
    if over := page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth"):
        PROBLEMS.append(f"{name}: {over}px sideways overflow")


def shot(page: Page, name: str, out: pathlib.Path) -> None:
    """The whole page: the window is made as tall as the content, so that the menu and header stay where they belong."""
    check(page, name)
    size = page.viewport_size
    height = page.evaluate("document.documentElement.scrollHeight")
    page.set_viewport_size({"width": size["width"], "height": max(size["height"], height)})
    page.mouse.move(0, 0)
    page.wait_for_timeout(500)
    page.screenshot(path=str(out / f"{name}.png"))
    page.set_viewport_size(size)
    print(name, flush=True)


def show(page: Page, path: str) -> None:
    page.goto(f"{APP}#/{path}")
    expect(page.get_by_role("status", name="Loading")).to_have_count(0)


def open_steps(page: Page) -> None:
    for button in page.get_by_role("button", name="Steps").all():
        button.click()


def runs_to_show(page: Page) -> dict[str, str]:
    """A verified run of a supplier that has an approval and documents, and one of an order."""
    token = page.evaluate("sessionStorage.getItem('pilot.session')")
    items = page.request.get(f"{D.url('api')}/v1/history?limit=100", headers={"Authorization": f"Bearer {token}"}).json()["items"]
    verified = [r for r in items if r["state"] == "SUCCEEDED"]
    supplier = sorted(r["id"] for r in verified if r["business_key"] == "SUP-7002") or [r["id"] for r in verified if r["workflow_id"] == "register_supplier"]
    order = [r["id"] for r in verified if r["workflow_id"] == "sync_fulfillment" and r["result"] == "full"] or [r["id"] for r in verified if r["workflow_id"] == "sync_fulfillment"]
    return {"run": supplier[0], "run-order": order[0]}


def review_pages(browser: Browser, out: pathlib.Path) -> None:
    """One folder per role, theme and size. A role gets the pages its menu offers, plus the two run pages."""
    for theme in ("dark", "light"):
        for size, width, height in (("desktop", 1440, 900), ("phone", 390, 844)):
            signed_out = out / f"sign-in-{theme}-{size}"
            signed_out.mkdir(parents=True, exist_ok=True)
            shot(open_page(browser, width, height, None, theme), "sign-in", signed_out)
            for who in ("operator", "approver", "auditor"):
                folder = out / f"{who}-{theme}-{size}"
                folder.mkdir(parents=True, exist_ok=True)
                page = open_page(browser, width, height, who, theme)
                if size == "phone":                                             # the menu is a drawer on a phone
                    page.get_by_role("button", name="Toggle Sidebar").click()
                    expect(page.get_by_role("navigation", name="Main")).to_be_visible()
                else:
                    expect(page.get_by_role("navigation", name="Main")).to_be_visible()
                menu = page.get_by_role("navigation", name="Main").get_by_role("link")
                offered = [href.split("#/")[-1] for href in menu.evaluate_all("links => links.map(a => a.getAttribute('href'))")]
                if size == "phone":
                    page.wait_for_timeout(500)
                    page.screenshot(path=str(folder / "menu.png"))
                runs = runs_to_show(page)
                for path in [*offered, f"runs/{runs['run']}", f"runs/{runs['run-order']}"]:
                    name = {f"runs/{runs['run']}": "run", f"runs/{runs['run-order']}": "run-order"}.get(path, path or "overview")
                    page.goto("about:blank")                                    # a fresh load, so no drawer or open section carries over
                    show(page, path)
                    if name == "workflows":
                        open_steps(page)
                        expect(page.get_by_text("Read the supplier", exact=True)).to_be_visible()
                    if name == "approvals" and who != "operator":
                        expect(page.get_by_role("group", name="Documents")).to_be_visible()
                    shot(page, name, folder)
                page.context.close()


def pages(browser: Browser, out: pathlib.Path, width: int, theme: str = "dark", suffix: str = "") -> None:
    height = 900 if width < 1600 else 1080
    shot(open_page(browser, width, height, None, theme), f"sign-in{suffix}", out)
    operator = open_page(browser, width, height, "operator", theme)
    runs = runs_to_show(operator)
    for path, name in (("overview", "overview"), ("runs", "runs"), (f"runs/{runs['run']}", "run"), (f"runs/{runs['run-order']}", "run-order"),
                       ("exceptions", "exceptions"), ("workflows", "workflows"), ("new-run", "new-run")):
        show(operator, path)
        if name == "workflows":
            open_steps(operator)
            expect(operator.get_by_text("Read the supplier", exact=True)).to_be_visible()
        shot(operator, f"{name}{suffix}", out)
    approver = open_page(browser, width, height, "approver", theme)
    show(approver, "approvals")
    expect(approver.get_by_role("group", name="Documents")).to_be_visible()
    shot(approver, f"approvals{suffix}", out)


def main() -> None:
    review = "--review" in sys.argv
    out = ROOT / "docs" / ("review" if review else "screenshots")
    out.mkdir(parents=True, exist_ok=True)
    for old in out.rglob("*.png"):
        old.unlink()
    with sync_playwright() as p:
        browser = p.chromium.launch()
        if review:
            review_pages(browser, out)
        else:
            pages(browser, out, 1440)
            phone = open_page(browser, 390, 800, "operator")
            show(phone, f"runs/{runs_to_show(phone)['run']}")
            shot(phone, "phone", out)
        browser.close()
    if PROBLEMS:
        sys.exit("\n".join(sorted(set(PROBLEMS))))


if __name__ == "__main__":
    main()
