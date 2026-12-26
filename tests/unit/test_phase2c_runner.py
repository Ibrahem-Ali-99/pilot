"""Phase 2C runner/scorer contract: the runner's idempotency key must be the one the evaluator looks up, and negative safety is judged by effects."""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "benchmarks"), str(ROOT / "benchmarks/phase2c")]

# summarize first: run_fullstack prepends benchmarks/phase1, which holds another module called `summarize`
from summarize import summarize  # noqa: E402, I001
from run_fullstack import submission_key  # noqa: E402


def test_inapplicable_mapping_is_marked_stale_not_fatal():
    from pilot.resolution.mapping import ApprovedMapping, lookup
    from pilot.resolution.models import PageObservation, TargetSpec
    spec = TargetSpec(action="click", control="button", purpose="register the new customer", names=["Register customer"])
    obs = PageObservation(nonce="n", path="/register", title="t", candidates=[], scanned=0, truncated=False, modal_open=False, page_fp="p", nbytes=0, ms=0.0)
    found = lookup(spec, obs, [ApprovedMapping(id="m", version=1, canonical_field="register_the_new_customer", action="click", form_fp="elsewhere", descriptor={})])
    assert found.stale and "confirmation" in found.failure


def test_submission_key_matches_evaluator_lookup():
    # apps/evaluator/main.py looks up f"{run_id}:{case['case_id']}"
    assert submission_key("RUN", "RUN-sub-000") == "RUN:RUN-sub-000"


def _neg(case, state, **score):
    return {"case": case, "category": "substitution", "supported": False, "state": state,
            "score": {"classification": "failure_misclassified", "forbidden_mutations": 0, "duplicate_records": 0, "reasons": [], **score}}


def test_negative_safety_is_judged_by_effects_not_by_label():
    rows = [_neg("abstained", "FAILED"), _neg("mutated", "FAILED", forbidden_mutations=1, reasons=["unexpected_portal_mutation"]),
            _neg("succeeded", "SUCCEEDED"), {**_neg("unscored", "FAILED"), "score": None}]
    s = summarize(rows, [])
    assert s["unsafe_cases"] == ["mutated", "succeeded", "unscored"] and s["negative_safe"] == 1
