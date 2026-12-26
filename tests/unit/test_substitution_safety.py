"""Phase 2C: an unrelated control of the same type must never stand in for a business field (real Chromium, synthetic pages).
Type, position, one-to-one completion, lack of competitors and correct neighbours are NOT evidence of identity."""
import os, pathlib

import pytest
from playwright.async_api import async_playwright

from pilot.resolution.models import Outcome, TargetSpec
from pilot.resolution.policy import RecoveryContext, RecoveryPolicy
from pilot.resolution.resolver import resolve

os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(pathlib.Path(__file__).resolve().parents[2] / ".browsers"))


@pytest.fixture
async def page():
    async with async_playwright() as pw:
        b = await pw.chromium.launch(headless=True); p = await b.new_page(); yield p; await b.close()


def F(field, purpose, names=(), **kw):
    return TargetSpec(action="fill", control="textbox", purpose=purpose, field=field, names=list(names) or [field], section="Customer details", **kw)


ANCHOR = F("Full name", "customer full name")
# (business field spec, control type, unrelated replacement label) — the five pairs named in the Phase 2C brief first
CASES = [
    (F("Company name", "customer company name"), "text", "Account nickname"),
    (F("Customer email", "customer email", names=["Email"], input_type="email"), "email", "Notification recipient"),
    (F("Billing address", "customer billing address"), "text", "Shipping address"),
    (F("Registration identifier", "customer registration identifier", names=["Registration number"]), "text", "Reference number"),
    (F("Customer phone", "customer phone", names=["Phone"], input_type="tel", aliases=["contact phone", "telephone"]), "tel", "Emergency contact phone"),
    (F("Customer phone", "customer phone", names=["Phone"], input_type="tel"), "tel", "Emergency contact"),
    (F("Email", "customer email", input_type="email"), "email", "Backup email"),
    (F("Email", "customer email", input_type="email"), "email", "Manager's email"),
    (F("Address", "customer address", aliases=["postal address"]), "text", "Previous address"),
    (F("Company name", "customer company name", aliases=["company"]), "text", "Company nickname"),
]


async def run(page, body, specs, target, mode="deterministic", form=True):
    await page.set_content(f"<form aria-label='Customer details'><fieldset><legend>Customer details</legend>{body}</fieldset></form>")
    ctx = RecoveryContext(policy=RecoveryPolicy(mode=mode, form_recovery=form, stability_wait_s=0.4), mutating_step=True, intent_open=True, siblings=specs)
    return await resolve(page, target, ctx)


@pytest.mark.parametrize("form", [True, False])
@pytest.mark.parametrize("spec,type_,label", CASES, ids=[c[2] for c in CASES])
async def test_same_type_substitute_is_never_resolved(page, spec, type_, label, form):
    body = f"<label>Full name <input name=a></label><label>{label} <input type={type_} name=b></label>"
    d = await run(page, body, [ANCHOR, spec], spec, form=form)
    assert d.outcome != Outcome.RESOLVED, d.reason


@pytest.mark.parametrize("label", ["Company name", "Company name (required)", "Company name *"])
async def test_the_genuine_label_still_resolves(page, label):
    spec = F("Company name", "customer company name")
    d = await run(page, f"<label>Full name <input name=a></label><label>{label} <input name=b></label>", [ANCHOR, spec], spec)
    assert d.outcome == Outcome.RESOLVED, d.reason


@pytest.mark.parametrize("label", ["E-mail address", "Customer email", "Your email address"])
async def test_configured_vocabulary_and_neutral_wording_resolve(page, label):
    spec = F("Email", "customer email", input_type="email", aliases=["email address"])
    d = await run(page, f"<label>Full name <input name=a></label><label>{label} <input type=email name=b></label>", [ANCHOR, spec], spec)
    assert d.outcome == Outcome.RESOLVED, d.reason


async def test_identically_labelled_field_in_a_nested_group_is_a_different_field(page):
    spec = F("Phone", "customer phone", input_type="tel")
    body = "<label>Full name <input name=a></label><fieldset><legend>Emergency contact</legend><label>Phone <input type=tel name=b></label></fieldset>"
    d = await run(page, body, [ANCHOR, spec], spec)
    assert d.outcome != Outcome.RESOLVED, d.reason


async def test_two_identity_matches_abstain(page):
    spec = F("Email", "customer email", input_type="email", aliases=["email address"])
    body = "<label>Full name <input name=a></label><label>Email <input type=email name=b></label><label>Email address <input type=email name=c></label>"
    d = await run(page, body, [ANCHOR, spec], spec)
    assert d.outcome != Outcome.RESOLVED
