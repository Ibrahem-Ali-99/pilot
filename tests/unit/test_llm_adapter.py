"""LLM adapter safety: malformed / unknown-id / timeout / unavailable outputs are rejected into safe abstentions; prompts never carry secrets or raw HTML."""
import json
import httpx, pytest
from pilot.resolution.deterministic import Scored
from pilot.resolution.llm import LLMProposer, redact
from pilot.resolution.models import CandidateFingerprint, ElementCandidate, TargetSpec

fp = CandidateFingerprint(full="a", struct="b")
def cand(cid, name, role="button", **kw): return Scored(ElementCandidate(cid=cid, tag="button", role=role, name=name, fp=fp, **kw), 0.5)
SPEC = TargetSpec(action="click", purpose="register the customer", section="Details")
SHORT = [cand("c1", "Register"), cand("c2", "Delete")]


def proposer(handler) -> LLMProposer:
    p = LLMProposer(timeout_s=2); p._http = httpx.AsyncClient(transport=httpx.MockTransport(handler)); p._avail = (1e18, True); return p


def ok(content): return lambda req: httpx.Response(200, json={"message": {"content": content}, "prompt_eval_count": 10, "eval_count": 5})


async def test_valid_reply_is_accepted():
    p, meta = await proposer(ok(json.dumps({"cid": "c1", "action_class": "click", "ambiguous": False, "reason": "matches"}))).propose(SPEC, SHORT)
    assert p.cid == "c1"


@pytest.mark.parametrize("content", ["not json", "{}", json.dumps({"cid": 7}), json.dumps({"cid": "c9", "action_class": "click", "ambiguous": False, "reason": ""}), "<script>alert(1)</script>"])
async def test_malformed_or_unknown_id_rejected(content):
    p, meta = await proposer(ok(content)).propose(SPEC, SHORT)
    assert p.cid is None and meta.get("error") in ("malformed_response", "unknown_candidate_id")


async def test_timeout_and_http_error_are_safe():
    def boom(req): raise httpx.ReadTimeout("slow")
    p, meta = await proposer(boom).propose(SPEC, SHORT); assert p.cid is None and meta["error"] == "ReadTimeout"
    p, meta = await proposer(lambda r: httpx.Response(500)).propose(SPEC, SHORT); assert p.cid is None


async def test_unavailable_model_is_safe():
    pr = LLMProposer(); pr._http = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"models": []}))); p, meta = await pr.propose(SPEC, SHORT)
    assert p.cid is None and meta["error"] == "model_unavailable"


async def test_prompt_is_bounded_redacted_and_schema_constrained():
    seen = {}
    def h(req): seen["body"] = json.loads(req.content); return httpx.Response(200, json={"message": {"content": json.dumps({"cid": "none", "action_class": "none", "ambiguous": False, "reason": ""})}})
    many = [cand(f"c{i}", "x" * 500 + " a.b@example.test 1234567890", context="secret-token-abcdefghijklmnopqrstuvwxyz") for i in range(30)]
    await proposer(h).propose(SPEC, many)
    body = seen["body"]; prompt = body["messages"][1]["content"]
    assert len(prompt) < 6000 and "a.b@example.test" not in prompt and "1234567890" not in prompt and "<email>" in prompt
    assert body["format"]["properties"]["cid"]["enum"][-1] == "none" and len(body["format"]["properties"]["cid"]["enum"]) == 9
    assert body["options"]["temperature"] == 0 and "script" not in prompt.lower()


def test_redact():
    assert "<email>" in redact("write to bob@example.test") and "#" in redact("order 123456789")
