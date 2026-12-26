"""Phase 2B whole-form assignment: one-to-one, closed-form forcing, ambiguity, hard constraints (real Chromium, synthetic pages)."""
import os, pathlib
import pytest
from playwright.async_api import async_playwright

from pilot.resolution.form import plan_form
from pilot.resolution.models import Consequence, TargetSpec
from pilot.resolution.observe import observe
from pilot.resolution.validator import lexical_evidence

os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(pathlib.Path(__file__).resolve().parents[2] / ".browsers"))


@pytest.fixture
async def page():
    async with async_playwright() as pw:
        b = await pw.chromium.launch(headless=True); p = await b.new_page(); yield p; await b.close()


def F(names, purpose, **kw): return TargetSpec(action=kw.pop("action", "fill"), control="textbox", purpose=purpose, names=names, section="Customer details", **kw)
NAME, COMPANY, EMAIL = F(["Full name"], "customer full name"), F(["Company name"], "customer company name"), F(["Email"], "customer email", input_type="email")


def html(body, legend="Client information"): return f"<form><fieldset><legend>{legend}</legend>{body}</fieldset></form>"


async def plan(page, body, specs, **kw):
    await page.set_content(html(body, **kw)); obs = await observe(page); return plan_form(specs, obs, lexical_evidence), obs


async def test_synonym_is_not_resolved_by_elimination_in_closed_form(page):
    """Phase 2C requirement (replaces the Phase 2B expectation): being the last unmatched control for the last unmatched field is not identity."""
    p, _ = await plan(page, "<label>Full name <input name=a></label><label>Organisation <input name=b></label><label>E-mail <input type=email name=c></label>", [NAME, COMPANY, EMAIL])
    assert set(p.pairs) == {0, 2} and 1 in p.unresolved


async def test_configured_synonym_is_assigned_one_to_one(page):
    company = F(["Company name"], "customer company name", aliases=["organisation"])
    p, obs = await plan(page, "<label>Full name <input name=a></label><label>Organisation <input name=b></label><label>E-mail <input type=email name=c></label>", [NAME, company, EMAIL])
    assert set(p.pairs) == {0, 1, 2}
    assert next(x for x in obs.candidates if x.cid == p.pairs[1].cid).label.startswith("Organisation") and p.pairs[1].sources == ["identity"]


async def test_open_form_with_extra_field_is_not_forced(page):
    """An additional unrelated text input makes the remaining assignment non-unique: the unanchored field must stay unresolved."""
    p, _ = await plan(page, "<label>Full name <input name=a></label><label>Organisation <input name=b></label><label>Referral code <input name=d></label><label>E-mail <input type=email name=c></label>", [NAME, COMPANY, EMAIL])
    assert 1 not in p.pairs and 1 in p.unresolved


async def test_two_unanchored_text_fields_are_never_guessed(page):
    p, _ = await plan(page, "<label>Alpha <input name=a></label><label>Beta <input name=b></label>", [NAME, COMPANY])
    assert not p.pairs


async def test_one_control_cannot_serve_two_fields(page):
    """Both specs lexically resemble 'Name'; the single control may serve at most one (and only when the assignment is unambiguous)."""
    p, _ = await plan(page, "<label>Name <input name=a></label><label>Phone <input type=tel name=b></label>", [F(["Contact name"], "contact name"), F(["Customer name"], "customer name")])
    assert len({x.cid for x in p.pairs.values()}) == len(p.pairs)


async def test_type_is_a_hard_constraint(page):
    p, obs = await plan(page, "<label>Name <input name=a></label><label>Mail <input name=b></label>", [NAME, EMAIL])
    assert 2 not in p.pairs and all(next(c for c in obs.candidates if c.cid == x.cid).input_type != "email" for x in p.pairs.values())


async def test_ambiguous_duplicate_forms_abstain(page):
    one = "<form><fieldset><legend>Customer details</legend><label>Full name <input name=a></label><label>Email <input type=email name=b></label></fieldset></form>"
    await page.set_content(one + one); obs = await observe(page)
    p = plan_form([NAME, EMAIL], obs, lexical_evidence); assert not p.ok and "ambiguous" in p.reason


async def test_consequential_controls_are_never_planned(page):
    sub = TargetSpec(action="click", control="button", purpose="register customer", names=["Register"], section="Customer details", consequence=Consequence.CONSEQUENTIAL)
    p, _ = await plan(page, "<label>Full name <input name=a></label><label>Email <input type=email name=b></label><button>Register</button>", [NAME, EMAIL, sub])
    assert 2 not in p.pairs


async def test_model_proposal_cannot_borrow_form_evidence(page):
    """Form evidence is only usable for proposals the deterministic planner itself produced and the fresh-observation plan re-confirms; a model proposal never inherits it."""
    from pilot.resolution.models import ResolutionProposal, Tier
    from pilot.resolution.policy import RecoveryContext, RecoveryPolicy
    from pilot.resolution.validator import validate
    body = "<label>Full name <input name=a></label><label>Organisation <input name=b></label><label>Zzz <input name=d></label><label>E-mail <input type=email name=c></label>"
    specs = [NAME, COMPANY, EMAIL]; await page.set_content(html(body)); obs = await observe(page); fresh = await observe(page, prev_nonce=obs.nonce)
    plan = plan_form(specs, fresh, lexical_evidence)
    ctx = RecoveryContext(policy=RecoveryPolicy(mode="hybrid", form_recovery=True), mutating_step=True, intent_open=True, siblings=specs)
    zzz = next(c.cid for c in obs.candidates if c.label.startswith("Zzz"))
    v = validate(COMPANY, ResolutionProposal(source="llm", cid=zzz), Tier.T3_LLM, obs, fresh, ctx, uncovered=(True, ""), form_plan=plan, form_idx=1)
    assert not v.ok and "semantic_evidence" in v.failed


async def test_control_assigned_to_another_field_is_rejected(page):
    from pilot.resolution.models import ResolutionProposal, Tier
    from pilot.resolution.policy import RecoveryContext, RecoveryPolicy
    from pilot.resolution.validator import validate
    await page.set_content(html("<label>Full name <input name=a></label><label>Company name <input name=b></label>")); obs = await observe(page); fresh = await observe(page, prev_nonce=obs.nonce)
    ctx = RecoveryContext(policy=RecoveryPolicy(mode="deterministic"), mutating_step=True, intent_open=True, siblings=[NAME, COMPANY])
    name_cid = next(c.cid for c in obs.candidates if c.label.startswith("Full name"))
    v = validate(COMPANY, ResolutionProposal(source="llm", cid=name_cid), Tier.T3_LLM, obs, fresh, ctx, uncovered=(True, ""), taken_by_others={name_cid})
    assert not v.ok and "one_to_one" in v.failed
