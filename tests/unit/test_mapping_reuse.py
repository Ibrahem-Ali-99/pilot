"""Phase 2C approved-mapping reuse: revalidated against the live page on every use (real Chromium, synthetic pages)."""
import os, pathlib

import pytest
from playwright.async_api import async_playwright

from pilot.resolution.mapping import ApprovedMapping, canonical_field, recovery_request
from pilot.resolution.models import Consequence, Outcome, TargetSpec, Tier
from pilot.resolution.policy import RecoveryContext, RecoveryPolicy
from pilot.resolution.resolver import resolve

os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(pathlib.Path(__file__).resolve().parents[2] / ".browsers"))


@pytest.fixture
async def page():
    async with async_playwright() as pw:
        b = await pw.chromium.launch(headless=True); p = await b.new_page(); yield p; await b.close()


NAME = TargetSpec(action="fill", control="textbox", purpose="customer full name", field="Full name", names=["Full name"], section="Customer details")
COMPANY = TargetSpec(action="fill", control="textbox", purpose="customer company name", field="Company name", names=["Company name"], section="Customer details")
EMAIL = TargetSpec(action="fill", control="textbox", purpose="customer email", field="Email", names=["Email"], section="Customer details", input_type="email")
SUBMIT = TargetSpec(action="click", control="button", purpose="register the new customer", names=["Register customer"], section="Customer details", must_not=["delete registration"],
                    consequence=Consequence.CONSEQUENTIAL, allowed_tiers=[Tier.T2_DETERMINISTIC])
SPECS = [NAME, COMPANY, EMAIL, SUBMIT]


def form(body, legend="Client record"): return f"<form aria-label='{legend}'><fieldset><legend>{legend}</legend>{body}</fieldset></form>"


BODY = "<label>Full name <input name=a></label><label>Registered Trading Entity <input name=b></label><label>Email <input type=email name=c></label><button type=button>Onboard</button><button type=button>Delete registration</button>"


async def observe_request(page, html):
    from pilot.resolution.observe import observe
    await page.set_content(html); return {(i["canonical_field"], i["action"]): i for i in recovery_request(SPECS, await observe(page))}


def approve(item, label, n=1, mid="m1"):
    c = next(x for x in item["candidates"] if x["label"] == label)
    return ApprovedMapping(id=mid, version=n, canonical_field=item["canonical_field"], action=item["action"], form_fp=c["form_fp"], descriptor=c["descriptor"])


async def go(page, html, spec, approved):
    await page.set_content(html)
    async def provider(): return approved
    ctx = RecoveryContext(policy=RecoveryPolicy(mode="deterministic", form_recovery=True, stability_wait_s=0.4), mutating_step=True, intent_open=True, siblings=SPECS, mappings=provider)
    return await resolve(page, spec, ctx)


async def test_request_lists_only_what_the_page_does_not_identify(page):
    req = await observe_request(page, form(BODY))
    assert set(req) == {("company_name", "fill"), ("register_the_new_customer", "click")}
    company = req[("company_name", "fill")]
    refused = {c["label"]: c["refused"] for c in company["candidates"]}
    assert refused["Registered Trading Entity"] == "" and "full_name" in refused["Full name"]
    buttons = {c["label"]: c["refused"] for c in req[("register_the_new_customer", "click")]["candidates"]}
    assert buttons["Onboard"] == "" and buttons["Delete registration"]


async def test_approved_mapping_resolves_field_and_submit_independent_of_order(page):
    req = await observe_request(page, form(BODY))
    approved = [approve(req[("company_name", "fill")], "Registered Trading Entity"), approve(req[("register_the_new_customer", "click")], "Onboard", mid="m2")]
    shuffled = form("<button type=button>Delete registration</button><label>Email <input type=email name=z></label><label>Registered Trading Entity <input name=q></label><button type=button>Onboard</button><label>Full name <input name=w></label>")
    for spec in (COMPANY, SUBMIT):
        d = await go(page, shuffled, spec, approved)
        assert d.outcome == Outcome.RESOLVED, (spec.purpose, d.reason)


@pytest.mark.parametrize("change", [
    BODY + "<label>Account nickname <input name=n></label>",                                   # control added
    BODY.replace("Email <input type=email", "Notification recipient <input type=email"),        # another field substituted
    BODY.replace("Registered Trading Entity", "Trading nickname"),                             # mapped field relabelled
])
async def test_materially_changed_form_invalidates_the_mapping(page, change):
    req = await observe_request(page, form(BODY))
    d = await go(page, form(change), COMPANY, [approve(req[("company_name", "fill")], "Registered Trading Entity")])
    assert d.outcome != Outcome.RESOLVED and "confirmation" in d.reason


async def test_a_mapping_from_another_interface_does_not_block_a_field_the_page_names_itself(page):
    req = await observe_request(page, form(BODY))
    approved = [approve(req[("company_name", "fill")], "Registered Trading Entity"), approve(req[("register_the_new_customer", "click")], "Onboard", mid="m2")]
    other = form("<label>Full name <input name=a></label><label>Company name <input name=b></label><label>Email <input type=email name=c></label><button type=button>Register customer</button>", legend="Customer details")
    for spec in (COMPANY, SUBMIT):
        d = await go(page, other, spec, approved)
        assert d.outcome == Outcome.RESOLVED, (spec.purpose, d.reason)


async def test_changed_section_is_outside_the_scope(page):
    req = await observe_request(page, form(BODY))
    d = await go(page, form(BODY, legend="Supplier record"), COMPANY, [approve(req[("company_name", "fill")], "Registered Trading Entity")])
    assert d.outcome != Outcome.RESOLVED


async def test_two_fields_mapped_to_one_control_stop(page):
    req = await observe_request(page, form(BODY))
    a = approve(req[("company_name", "fill")], "Registered Trading Entity")
    b = ApprovedMapping(id="m9", version=1, canonical_field="full_name", action="fill", form_fp=a.form_fp, descriptor=a.descriptor)
    d = await go(page, form(BODY), COMPANY, [a, b])
    assert d.outcome != Outcome.RESOLVED and "conflicting" in d.reason


async def test_revoked_mapping_is_simply_absent_and_the_field_abstains(page):
    d = await go(page, form(BODY), COMPANY, [])
    assert d.outcome != Outcome.RESOLVED


async def test_mapping_cannot_authorise_a_sensitive_button_or_a_second_action(page):
    """Even a stored (bad) approval does not get past the validator: the delete button keeps its verb class and prohibition."""
    req = await observe_request(page, form(BODY))
    bad = approve(req[("register_the_new_customer", "click")], "Delete registration")
    d = await go(page, form(BODY), SUBMIT, [bad])
    assert d.outcome != Outcome.RESOLVED and "validator rejected" in d.reason


async def test_mapping_does_not_bypass_the_operation_intent(page):
    req = await observe_request(page, form(BODY))
    ok = approve(req[("register_the_new_customer", "click")], "Onboard")
    await page.set_content(form(BODY))
    async def provider(): return [ok]
    ctx = RecoveryContext(policy=RecoveryPolicy(mode="deterministic", stability_wait_s=0.4), mutating_step=True, intent_open=False, siblings=SPECS, mappings=provider)
    d = await resolve(page, SUBMIT, ctx)
    assert d.outcome != Outcome.RESOLVED and "intent" in d.reason


async def test_record_context_still_gates_a_mapped_control(page):
    spec = TargetSpec(action="click", control="button", purpose="open the customer", names=["Open"], business_object="SRC-0007", section="Rows")
    html = "<form aria-label='Rows'><table><tr><td>SRC-0099</td><td><button type=button>View record</button></td></tr></table></form>"
    from pilot.resolution.mapping import descriptor, form_fingerprint
    from pilot.resolution.observe import observe
    await page.set_content(html); obs = await observe(page); c = obs.candidates[0]
    m = ApprovedMapping(id="m", version=1, canonical_field=canonical_field(spec), action="click", form_fp=form_fingerprint(obs, c.form), descriptor=descriptor(c))
    d = await go(page, html, spec, [m])
    assert d.outcome != Outcome.RESOLVED
