"""Worker-side GatewayProposer: typed wire request only; every failure mode degrades to abstention (never a guess) and enters a short cooldown."""
import json, httpx, pytest
from pilot.resolution.deterministic import Scored
from pilot.resolution.llm import GatewayProposer
from pilot.resolution.models import CandidateFingerprint, ElementCandidate, TargetSpec

SPEC = TargetSpec(action="fill", control="textbox", purpose="customer company", names=["Company name"], section="Customer details")
def cand(i, name): return Scored(ElementCandidate(cid=f"c{i}", tag="input", role="textbox", name=name, label=name, section="Customer details", fp=CandidateFingerprint(full=f"f{i}", struct=f"s{i}")), 0.5)
SHORT = [cand(1, "Organisation"), cand(2, "Postal code")]


def proposer(handler):
    p = GatewayProposer(url="http://gw.test", token="tok"); p._http = httpx.AsyncClient(transport=httpx.MockTransport(handler)); return p


async def test_wire_request_is_typed_and_carries_no_prompt():
    seen = {}
    def h(req):
        seen["body"] = json.loads(req.content); seen["auth"] = req.headers["authorization"]; return httpx.Response(200, json={"cid": "c1", "action_class": "fill", "ambiguous": False, "reason": "ok"})
    p, meta = await proposer(h).propose(SPEC, SHORT)
    assert p.cid == "c1" and seen["auth"] == "Bearer tok" and set(seen["body"]) == {"task", "candidates"} and not ({"prompt", "model", "options", "system"} & set(seen["body"]))
    from pilot.inference.schema import SelectRequest; SelectRequest.model_validate(seen["body"])            # the worker's payload satisfies the gateway's strict schema


@pytest.mark.parametrize("resp", [httpx.Response(401), httpx.Response(503), httpx.Response(429), httpx.Response(502), httpx.Response(200, json={"cid": "c9"}), httpx.Response(200, json={"cid": 7})])
async def test_every_failure_is_an_abstention(resp):
    p, meta = await proposer(lambda r: resp).propose(SPEC, SHORT)
    assert p.cid is None and ("error" in meta)


async def test_connection_failure_enters_cooldown_and_stops_hammering():
    calls = []
    def h(req): calls.append(1); raise httpx.ConnectError("down")
    pr = proposer(h); a, _ = await pr.propose(SPEC, SHORT); b, m = await pr.propose(SPEC, SHORT)
    assert a.cid is None and b.cid is None and len(calls) == 1 and m["error"] == "gateway_cooldown"
