"""Generated id/name attributes carry no meaning: they must not change a candidate's score from one page load to the next. Readable identifiers stay as evidence."""
import pytest
from pilot.resolution.deterministic import score_candidate
from pilot.resolution.models import CandidateFingerprint, ElementCandidate, TargetSpec

SPEC = TargetSpec(action="fill", control="textbox", purpose="customer company", field="company", names=["Company name"], section="Customer details")


def cand(attrs): return ElementCandidate(cid="c1", tag="input", role="textbox", name="Employer", label="Employer", section="Customer details", attrs=attrs, fp=CandidateFingerprint(full="f", struct="s"))


@pytest.mark.parametrize("attrs", [{"id": "i56c90d", "name": "nde0182"}, {"id": "ia8ccaa", "name": "nea4bce"}, {"id": "ibd3e7b", "name": "ncca0182"}, {"name": "nefdcdf"}, {"id": "f-3fa85f64-5717"}])
def test_opaque_identifiers_do_not_affect_the_score(attrs):
    assert score_candidate(SPEC, cand(attrs)).score == score_candidate(SPEC, cand({})).score


@pytest.mark.parametrize("attrs", [{"name": "company_name"}, {"id": "companyName"}, {"name": "company2"}])
def test_readable_identifiers_remain_evidence(attrs):
    assert score_candidate(SPEC, cand(attrs)).score > score_candidate(SPEC, cand({})).score
