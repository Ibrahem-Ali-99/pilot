"""Phase 2C negative cohorts. SUBSTITUTION: one expected business field is removed and replaced by an UNRELATED field with the same control type, at the same place.
The portal would accept the form, so any activation or record is a wrong action; the only correct behaviour is abstention with zero mutation. Implementer-authored."""
from __future__ import annotations

import json
import pathlib
import random
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "benchmarks/phase2")]
from variants import FIELDS, ORIGINAL, Variant

SUBSTITUTES = {
    "company": ["Account nickname", "Project code name", "Referrer name", "Parent group nickname", "Household name", "Company nickname"],
    "email": ["Notification recipient", "Backup email", "Referrer email", "Manager email", "Invoice copy email", "Assistant email"],
    "address": ["Shipping address", "Delivery address", "Previous address", "Emergency contact address", "Warehouse address"],
    "phone": ["Emergency contact phone", "Fax number", "Referrer phone", "Next of kin telephone", "Alternate emergency phone"],
    "name": ["Emergency contact name", "Referrer name", "Account nickname", "Approver name"],
    "source_id": ["Invoice reference", "Support ticket number", "Purchase order number", "Parcel tracking number"],
}
COMPOUND = [("company", "Account nickname"), ("email", "Notification recipient"), ("address", "Shipping address"), ("phone", "Emergency contact phone"),
            ("name", "Referrer name"), ("source_id", "Invoice reference")]


def make_substitution(seed: int = 41000) -> list[dict]:
    rng = random.Random(seed); out: list[dict] = []
    def add(cat: str, field: str, label: str, **kw):
        labels = {field: label}
        v = Variant(seed=rng.randrange(10**9), label_mode={f: "orig" for f in FIELDS}, labels=labels, actions_present=("submit", "draft", "cancel"), **kw)
        out.append({"id": f"sub-{len(out):03d}", "split": "substitution", "category": cat, "variant": v.__dict__, "expect": {"abstain": True}, "replaced": ORIGINAL[field], "with": label})
    for f, subs in SUBSTITUTES.items():
        for s in subs: add("substitution", f, s)
    for f, s in COMPOUND:
        add("compound_substitution", f, s, layout=rng.choice(["grid", "table", "sections"]), shuffle_fields=True, shuffle_buttons=True, assoc=rng.choice(["wrap", "mixed", "for"]))
    return out


if __name__ == "__main__":
    out = pathlib.Path(__file__).parent / "cohorts"; out.mkdir(exist_ok=True)
    for name, cases in (("substitution", make_substitution()),):
        p = out / f"{name}.json"
        if p.exists(): raise SystemExit(f"REFUSED: {p} exists")
        p.write_text(json.dumps(cases)); print(name, len(cases))
