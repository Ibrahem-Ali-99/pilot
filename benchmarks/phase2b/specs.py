"""Target-spec builders for the Phase 2B ablation. legacy = Phase 2 specs (unchanged, for the paired 84-case comparison); rich = author-declared control kinds;
connector = rich + explicitly configured business vocabulary (connector_vocabulary.json). Connector knowledge is reported separately, never as generic adaptation."""
import json, pathlib, sys
ROOT = pathlib.Path(__file__).resolve().parents[2]; sys.path[:0] = [str(ROOT / "benchmarks/phase2")]
from corpus import action_spec, field_spec
VOCAB = json.load(open(pathlib.Path(__file__).parent / "connector_vocabulary.json", encoding="utf-8"))
def spec_for(logical: str, mode: str) -> dict:
    kind, name = logical.split(":", 1)
    if kind == "action":
        a = dict(action_spec(name))
        if mode == "connector" and name in VOCAB["_actions"]: a["aliases"] = VOCAB["_actions"][name]
        return a
    s = dict(field_spec(name))
    if mode in ("rich", "connector") and name == "address": s["input_type"] = "textarea"
    if mode == "connector": s["aliases"] = VOCAB[name][:12]
    return s
