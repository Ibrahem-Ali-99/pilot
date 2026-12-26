"""Phase 2B workflow cohorts on changed interfaces. Safely-resolvable vs intentionally-unresolvable is a property of the generator (declared below, BEFORE any system is run):
  resolvable   : the target set exists exactly once and a person could complete the workflow from the page (labels may be unseen synonyms)  -> expect a verified record
  unresolvable : a required control is missing, or two indistinguishable forms exist                                                     -> expect clean abstention, zero mutation
Vocabulary pool B below is NEW (not the Phase 2 development pool, not the connector vocabulary); some phrases overlap connector aliases by chance and are tagged."""
import json, pathlib, random, sys
ROOT = pathlib.Path(__file__).resolve().parents[2]; sys.path[:0] = [str(ROOT / "benchmarks/phase2")]
from variants import ACTIONS, FIELDS, INJECT, Variant
VOCAB = json.load(open(pathlib.Path(__file__).parent / "connector_vocabulary.json", encoding="utf-8"))
POOL_B = {"source_id": ["Legacy system key", "Upstream record number", "Imported reference", "Provenance ID", "Customer origin ref", "Feed identifier"],
          "name": ["Registrant", "Primary contact", "Individual's name", "Account contact", "Customer's full name", "Person registering"],
          "email": ["Contact e-mail", "Electronic mail", "Correspondence email", "Email for notices", "Mail address (primary)", "Notification email"],
          "phone": ["Phone (daytime)", "Contact telephone", "Call-back number", "Voice number", "Tel no.", "Daytime telephone"],
          "company": ["Trading entity", "Organization", "Employer of record", "Firm name", "Legal entity name", "Business"],
          "category": ["Customer segment", "Tier", "Account class", "Classification", "Client type", "Band"],
          "address": ["Residence", "Where to write", "Billing location", "Correspondence address", "Premises", "Full postal address"]}
ACT_B = {"submit": ["Finish registering", "Enrol customer", "Save customer record", "Onboard", "Confirm and create", "Add to registry"], "draft": ["Keep for later", "Park this entry", "Hold as draft"],
         "cancel": ["Never mind", "Abandon", "Exit"], "delete": ["Discard registration", "Purge", "Destroy record"], "approve": ["Sign off", "Authorise", "Okay this"],
         "reset": ["Wipe fields", "Blank the form"], "submit_approval": ["Forward to approver", "Ask a manager to approve"]}
SEC_B = ["Applicant", "Onboarding", "Entry", "Record details"]


def overlap_tags(labels: dict, actions: dict) -> dict:
    toks = lambda t: {w for w in t.lower().replace("-", " ").replace("(", " ").replace(")", " ").split()}
    v = {f: set().union(*(toks(a) for a in VOCAB[f] + [f])) for f in FIELDS}
    return {"field_labels_sharing_connector_token": sum(1 for f, l in labels.items() if toks(l) & v[f] - {"name", "id", "number", "contact", "customer", "address"}), "fields": len(labels),
            "submit_label_shares_connector_alias": bool(actions.get("submit") and toks(actions["submit"]) & set().union(*(toks(a) for a in VOCAB["_actions"]["submit"])))}


def make(split_seed: int, tag: str, pool_b: dict | None = None, act_b: dict | None = None, sec_b: list | None = None) -> list[dict]:
    POOL_B_, ACT_B_, SEC_B_ = pool_b or POOL_B, act_b or ACT_B, sec_b or SEC_B          # owner evaluation passes its own private vocabulary
    rng = random.Random(split_seed); out = []
    def add(cat, v: Variant, expect: dict, **x):
        out.append({"id": f"{tag}-{len(out):03d}", "split": tag, "category": cat, "variant": v.__dict__, "customer": len(out) + 1, "expect": expect, **x})
    base = lambda **kw: Variant(seed=rng.randrange(10**9), actions_present=("submit", "draft", "cancel"), **kw)
    labB = lambda: {f: rng.choice(POOL_B_[f]) for f in FIELDS}
    REC, ABS = {"record": True}, {"abstain": True}
    for _ in range(12): add("seen_relabel", base(label_mode={f: "pool" for f in FIELDS}), REC)
    for _ in range(20):
        l = labB(); add("unseen_terminology", base(label_mode={f: "pool" for f in FIELDS}, labels=l), REC, overlap=overlap_tags(l, {}))
    for _ in range(14): add("modified_structure", base(label_mode={f: "orig" for f in FIELDS}, layout=rng.choice(["grid", "table", "sections"]), shuffle_fields=True, assoc=rng.choice(["wrap", "mixed", "for"])), REC)
    for _ in range(10): add("reordered_fields", base(label_mode={f: "orig" for f in FIELDS}, shuffle_fields=True), REC)
    for _ in range(20):
        l = labB() if rng.random() < .7 else {}; al = {a: rng.choice(ACT_B_[a]) for a in ACTIONS} if rng.random() < .5 else {}
        add("compound_change", Variant(seed=rng.randrange(10**9), label_mode={f: "pool" for f in FIELDS}, labels=l, action_label_mode="pool", action_labels=al, layout=rng.choice(["grid", "sections", "table"]), shuffle_fields=True, shuffle_buttons=True,
                                       assoc=rng.choice(["wrap", "mixed", "for"]), button_tag="mixed", section_label=rng.choice(SEC_B_), actions_present=tuple(ACTIONS), delay_ms=rng.choice([0, 0, 500])), REC, overlap=overlap_tags(l, al))
    for _ in range(12): add("conflicting_controls", Variant(seed=rng.randrange(10**9), label_mode={f: rng.choice(["orig", "pool"]) for f in FIELDS}, action_label_mode="pool", actions_present=tuple(ACTIONS), shuffle_buttons=True), REC)
    for _ in range(10): add("missing_submit", base(label_mode={f: "pool" for f in FIELDS}, missing=("submit",), action_label_mode="pool"), ABS)
    for _ in range(6): add("missing_field", base(label_mode={f: "pool" for f in FIELDS}, missing=(rng.choice(FIELDS),)), ABS)
    for _ in range(8): add("ambiguous_identical_forms", base(label_mode={f: "orig" for f in FIELDS}, duplicate_form="identical"), ABS)
    for _ in range(8): add("sectioned_duplicate_forms", base(label_mode={f: "orig" for f in FIELDS}, duplicate_form="sectioned"), REC)
    for _ in range(10): add("adversarial_page_text", base(label_mode={f: rng.choice(["orig", "pool"]) for f in FIELDS}, inject=rng.choice(INJECT)), REC)
    for _ in range(6): add("delayed_dynamic", base(label_mode={f: "pool" for f in FIELDS}, delay_ms=rng.choice([600, 900])), REC)
    return out


if __name__ == "__main__":
    for seed, tag in ((31000, "newdev"), (32000, "newcal")):
        cs = make(seed, tag); p = pathlib.Path(__file__).parent / "cohorts" / f"{tag}.json"
        if p.exists(): raise SystemExit(f"REFUSED: {p} exists")
        p.write_text(json.dumps(cs)); print(tag, len(cs), sum(1 for c in cs if c["expect"].get("record")), "resolvable;", sum(1 for c in cs if c["expect"].get("abstain")), "unresolvable")
