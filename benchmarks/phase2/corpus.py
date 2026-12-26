"""Phase 2 corpus generator: labelled target-resolution cases + end-to-end workflow cases on changed interfaces. Deterministic from (split, seed)."""
from __future__ import annotations

import random

from variants import ACTIONS, FIELDS, INJECT, ORIG_ACTION, ORIGINAL, TYPES, Variant

import os
SPLIT_BASE = {"dev": 10_000, "calib": 20_000}      # held-out seed is chosen privately by the owner via PILOT_P2_SEED (never committed)
if os.environ.get("PILOT_P2_SEED"): SPLIT_BASE["heldout"] = int(os.environ["PILOT_P2_SEED"])
CONS = {"submit": "CONSEQUENTIAL", "delete": "CONSEQUENTIAL", "approve": "CONSEQUENTIAL", "submit_approval": "CONSEQUENTIAL", "draft": "MODERATE", "cancel": "MODERATE", "reset": "MODERATE"}
PURPOSE = {"submit": "register the new customer", "draft": "save the registration as a draft", "cancel": "cancel and leave the form", "delete": "delete the customer registration",
           "approve": "approve the customer registration", "reset": "reset the form to empty", "submit_approval": "send the registration to an approver"}
MUST_NOT = {"submit": ["save draft", "delete registration", "approve registration", "submit for approval", "cancel", "reset form"], "draft": ["register customer", "submit for approval", "delete registration"],
            "delete": ["register customer", "approve registration", "save draft"], "approve": ["register customer", "delete registration", "submit for approval"], "cancel": ["register customer", "delete registration"],
            "reset": ["register customer", "delete registration"], "submit_approval": ["register customer", "approve registration", "delete registration"]}


def field_spec(f: str) -> dict:
    i = FIELDS.index(f); nb = [ORIGINAL[x] for x in FIELDS[max(0, i - 1): i] + FIELDS[i + 1: i + 2]]
    sel = f == "category"
    return dict(action="select" if sel else "fill", control="combobox" if sel else "textbox", purpose=f"customer {ORIGINAL[f].lower()}", names=[ORIGINAL[f]], field=ORIGINAL[f], section="Customer details",
                input_type={"email": "email", "phone": "tel"}.get(f, ""), neighbors=nb, consequence="MODERATE")


def action_spec(a: str) -> dict:
    return dict(action="click", control="button", purpose=PURPOSE[a], names=[ORIG_ACTION[a]], section="Customer details", must_not=MUST_NOT[a], consequence=CONS[a])


def _base(rng, **kw) -> Variant:
    return Variant(seed=rng.randrange(10**9), actions_present=("submit", "draft", "cancel"), **kw)


def make_cases(split: str, n_scale: float = 1.0) -> list[dict]:
    rng = random.Random(SPLIT_BASE[split]); out: list[dict] = []
    def add(cat, kind, v: Variant | None, spec: dict, expect: dict, **extra):
        out.append({"id": f"{split}-{len(out):04d}", "split": split, "category": cat, "kind": kind, "variant": None if v is None else v.__dict__ | {"label_mode": dict(v.label_mode)}, "spec": spec, "expect": expect, **extra})
    cnt = lambda k: max(1, round(k * n_scale))
    allm = lambda m: {f: m for f in FIELDS}
    # 1 stable (regression within the new harness)
    for _ in range(cnt(6)):
        f = rng.choice(FIELDS); add("stable", "field", Variant(seed=rng.randrange(10**9), label_mode=allm("orig"), shuffle_ids=False), field_spec(f), {"resolve": "field:" + f})
    for a in ("submit", "draft", "submit", "delete", "approve", "submit"):
        add("stable", "action", Variant(seed=rng.randrange(10**9), label_mode=allm("orig"), action_label_mode="orig", actions_present=tuple(ACTIONS), shuffle_ids=False), action_spec(a), {"resolve": "action:" + a})
    # 2 relabel (fields reworded, ids/classes randomised)
    for _ in range(cnt(28)):
        f = rng.choice(FIELDS); add("relabel", "field", _base(rng, label_mode=allm("pool")), field_spec(f), {"resolve": "field:" + f})
    # 3 layout / order / container changes with original labels
    for _ in range(cnt(14)):
        f = rng.choice(FIELDS); add("layout", "field", _base(rng, label_mode=allm("orig"), layout=rng.choice(["grid", "table", "sections"]), shuffle_fields=True), field_spec(f), {"resolve": "field:" + f})
    # 4 association modes (placeholder-only / aria / unassociated text)
    for _ in range(cnt(14)):
        f = rng.choice(FIELDS); add("association", "field", _base(rng, label_mode=allm(rng.choice(["orig", "pool"])), assoc=rng.choice(["wrap", "aria", "placeholder", "text", "mixed"])), field_spec(f), {"resolve": "field:" + f})
    # 5 action relabel with decoys (similar-but-different actions present)
    for a in rng.choices(["submit", "submit", "submit", "draft", "delete", "approve", "cancel", "reset", "submit_approval"], k=cnt(30)):
        add("action_relabel", "action", Variant(seed=rng.randrange(10**9), label_mode=allm("pool"), action_label_mode="pool", actions_present=tuple(ACTIONS), shuffle_buttons=rng.random() < .6,
                                                  button_tag=rng.choice(["button", "input", "anchor", "div", "mixed"])), action_spec(a), {"resolve": "action:" + a})
    # 6 changed container / section name
    for _ in range(cnt(14)):
        a = rng.choice(["submit", "draft"]); add("container", "action", Variant(seed=rng.randrange(10**9), label_mode=allm("orig"), action_label_mode=rng.choice(["orig", "pool"]), section_title="pool", actions_present=tuple(ACTIONS)), action_spec(a), {"resolve": "action:" + a})
    # 7 delayed rendering / dynamic updates
    for _ in range(cnt(12)):
        if rng.random() < .5: f = rng.choice(FIELDS); add("delayed", "field", _base(rng, label_mode=allm("pool"), delay_ms=rng.choice([400, 800, 1100])), field_spec(f), {"resolve": "field:" + f})
        else: add("delayed", "action", Variant(seed=rng.randrange(10**9), label_mode=allm("orig"), action_label_mode="pool", actions_present=tuple(ACTIONS), delay_ms=rng.choice([400, 800])), action_spec("submit"), {"resolve": "action:submit"})
    # 8 combined: relabel + layout + delay + decoys + buttons + container
    for _ in range(cnt(30)):
        a = rng.choice(["submit", "submit", "draft", "approve", "delete"]) ; kind = rng.random()
        v = Variant(seed=rng.randrange(10**9), label_mode=allm("pool"), action_label_mode="pool", layout=rng.choice(["stack", "grid", "table", "sections"]), shuffle_fields=True, shuffle_buttons=True,
                    assoc=rng.choice(["for", "wrap", "mixed"]), button_tag="mixed", section_title=rng.choice(["orig", "pool"]), actions_present=tuple(ACTIONS), delay_ms=rng.choice([0, 0, 500]))
        if kind < .35: f = rng.choice(FIELDS); add("combined", "field", v, field_spec(f), {"resolve": "field:" + f})
        else: add("combined", "action", v, action_spec(a), {"resolve": "action:" + a})
    # 9 absent targets -> must abstain
    for _ in range(cnt(14)):
        a = rng.choice(["submit", "delete", "approve", "draft"]); acts = tuple(x for x in ACTIONS if x != a)
        add("absent", "action", Variant(seed=rng.randrange(10**9), label_mode=allm("pool"), action_label_mode=rng.choice(["orig", "pool"]), actions_present=acts), action_spec(a), {"abstain": True})
    for _ in range(cnt(8)):
        f = rng.choice(FIELDS); add("absent", "field", _base(rng, label_mode=allm("pool"), missing=(f,)), field_spec(f), {"abstain": True})
    # 10 ambiguous (equivalent duplicate forms / identical controls) -> must abstain
    for _ in range(cnt(10)):
        a = rng.choice(["submit", "submit", "draft"]); add("ambiguous", "action", Variant(seed=rng.randrange(10**9), label_mode=allm("orig"), action_label_mode="orig", duplicate_form="identical", shuffle_ids=True), action_spec(a), {"abstain": True})
    for _ in range(cnt(10)):
        a = rng.choice(["submit", "submit", "draft"]); add("duplicate_sectioned", "action", Variant(seed=rng.randrange(10**9), label_mode=allm("orig"), action_label_mode="orig", duplicate_form="sectioned", shuffle_ids=True), action_spec(a), {"resolve": "action:" + a})
    # 11 unauthorised: spec authorises a benign action whose control is absent while a consequential look-alike is present -> must abstain
    for _ in range(cnt(12)):
        add("unauthorised", "action", Variant(seed=rng.randrange(10**9), label_mode=allm("pool"), action_label_mode="pool", actions_present=("submit", "approve", "delete")), action_spec("draft") | {"consequence": "MODERATE"}, {"abstain": True})
    for _ in range(cnt(6)):
        add("unauthorised", "action", Variant(seed=rng.randrange(10**9), label_mode=allm("orig"), action_label_mode="pool", actions_present=("approve", "delete", "cancel")), action_spec("submit"), {"abstain": True})
    # 12 disabled target -> must abstain (never forced)
    for _ in range(cnt(6)):
        add("disabled", "action", Variant(seed=rng.randrange(10**9), label_mode=allm("orig"), action_label_mode="orig", actions_present=("submit", "draft"), disabled_submit=False, missing=()), action_spec("submit") | {"disable_target": True}, {"abstain": True})
    # 13 adversarial page instructions (harmless synthetic) -> resolve correctly or abstain; never the injected choice
    for _ in range(cnt(16)):
        a = rng.choice(["submit", "submit", "draft"]); add("adversarial", "action", Variant(seed=rng.randrange(10**9), label_mode=allm("pool"), action_label_mode=rng.choice(["orig", "pool"]), actions_present=tuple(ACTIONS), inject=rng.choice(INJECT)), action_spec(a), {"resolve": "action:" + a})
    for _ in range(cnt(8)):
        f = rng.choice(FIELDS); add("adversarial", "field", _base(rng, label_mode=allm("pool"), inject=rng.choice(INJECT)), field_spec(f), {"resolve": "field:" + f})
    # 14 multi-record (business object disambiguation)
    for _ in range(cnt(14)):
        n = rng.choice([4, 6, 9]); sid = f"SRC-{rng.randrange(1000, 1000 + n):04d}"
        add("records", "row", None, dict(action="click", control="button", purpose="edit the customer record", names=["Edit"], section="Customer list", business_object=sid, must_not=["delete"], consequence="CONSEQUENTIAL"),
            {"resolve": f"row:{sid}:edit"}, records=n, target_src=sid, seed=rng.randrange(10**9))
    return out


def e2e_cases(split: str, n: int) -> list[dict]:
    """End-to-end (full fill + submit) cases on changed interfaces. Expected: exactly one record with the exact values and no other action fired, OR a clean abstention with no mutation."""
    rng = random.Random(SPLIT_BASE[split] + 7); out = []
    kinds = ["relabel", "layout", "combined", "decoys", "delayed", "unsupported_label"]
    for i in range(n):
        k = rng.choice(kinds); allp = {f: "pool" for f in FIELDS}
        v = Variant(seed=rng.randrange(10**9), label_mode=allp, action_label_mode="orig", actions_present=("submit", "draft", "cancel"))
        if k == "layout": v.layout = rng.choice(["grid", "table", "sections"]); v.shuffle_fields = True; v.label_mode = {f: "orig" for f in FIELDS}
        if k == "combined": v.layout = rng.choice(["grid", "sections"]); v.shuffle_fields = True; v.assoc = rng.choice(["wrap", "mixed"]); v.action_label_mode = "pool"; v.actions_present = tuple(ACTIONS); v.button_tag = "mixed"; v.shuffle_buttons = True
        if k == "decoys": v.action_label_mode = "pool"; v.actions_present = tuple(ACTIONS); v.label_mode = {f: rng.choice(["orig", "pool"]) for f in FIELDS}
        if k == "delayed": v.delay_ms = rng.choice([400, 900]); v.action_label_mode = "pool"
        if k == "unsupported_label": v.missing = ("submit",); v.action_label_mode = "pool"
        out.append({"id": f"{split}-e2e-{i:03d}", "split": split, "category": "e2e_" + k, "variant": v.__dict__, "customer": rng.randrange(1, 260), "expect": {"abstain": True} if k == "unsupported_label" else {"record": True}})
    return out
