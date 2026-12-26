"""Adaptive variants of the Phase 1 register_customer workflow: identical steps / safeguards, plus an optional TargetSpec on every register-step locator.
The spec is workflow-AUTHOR configuration (what each target is meant to be); `connector` mode additionally carries explicitly configured business vocabulary."""
import copy, pathlib, sys
ROOT = pathlib.Path(__file__).resolve().parents[2]; sys.path[:0] = [str(ROOT / "src"), str(ROOT / "benchmarks/phase2b"), str(ROOT / "benchmarks/phase2")]
from pilot.workflows.registration import LABELS, definition_dict
from specs import spec_for
from pilot.workflows.models import WorkflowDefinition


def workflow_id(mode: str) -> str: return f"register_customer_adaptive_{mode}"


def definition_dict_adaptive(mode: str) -> dict:
    d = copy.deepcopy(definition_dict()); d["workflow_id"] = workflow_id(mode); d["name"] = f"Register approved CRM customer (adaptive recovery specs: {mode})"
    inv = {v: k for k, v in LABELS.items()}
    reg = next(s for s in d["steps"] if s["id"] == "register")
    for op in reg["actions"]:
        t = op.get("target")
        if not t: continue
        if t.get("by") == "label": t["spec"] = spec_for("field:" + inv[t["name"]], mode)
        elif t.get("by") == "role" and t.get("name") == "Register customer": t["spec"] = spec_for("action:submit", mode)
    return d


def definition_adaptive(mode: str) -> WorkflowDefinition: return WorkflowDefinition.model_validate(definition_dict_adaptive(mode))
