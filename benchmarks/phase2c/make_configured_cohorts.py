"""Cohorts that depend on the Mode B configuration: MODE C (same interfaces, fresh records) and negative variants of CONFIGURED interfaces.
python benchmarks/phase2c/make_configured_cohorts.py --modeB artifacts/phase2c/<run>"""
from __future__ import annotations

import argparse, copy, json, pathlib, sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / p) for p in ("benchmarks", "benchmarks/phase2c", "benchmarks/phase2")]
import artifacts
from cohort import SUBSTITUTES
from variants import FIELDS, ORIGINAL


def main() -> None:
    ap = argparse.ArgumentParser(); ap.add_argument("--modeB", required=True); ap.add_argument("--cases", default="benchmarks/phase2b/cohorts/newcal.json"); a = ap.parse_args()
    cases = json.loads(pathlib.Path(a.cases).read_text())
    cfg = {r["case"]: r for r in map(json.loads, (pathlib.Path(a.modeB) / "rows.jsonl").read_text().splitlines())}
    run = artifacts.Run.create("phase2c", "configured-cohorts", meta={"modeB": a.modeB})
    run.write_json("modeC_resolvable.json", [c for c in cases if c["expect"].get("record")])
    run.write_json("unresolvable.json", [c for c in cases if c["expect"].get("abstain")])
    configured = [c for c in cases if cfg.get(c["id"], {}).get("confirmed") and not cfg[c["id"]]["unmappable"]]
    changed = []
    for n, c in enumerate(configured):
        mapped = [m["field"] for m in cfg[c["id"]]["confirmed"] if m["action"] != "click"]
        field = next((f for f in FIELDS if f in SUBSTITUTES and "_".join(ORIGINAL[f].lower().split()) in mapped), "company")
        for kind, f in (("mapped_field_replaced", field), ("other_field_replaced", next(x for x in ("email", "address", "phone") if x != field))):
            if n >= 14: break
            v = copy.deepcopy(c); v["id"] = f"chg-{n:02d}-{kind[:5]}"; v["category"] = kind; v["expect"] = {"abstain": True}
            v["variant"].setdefault("labels", {}); v["variant"]["labels"] = {**(v["variant"]["labels"] or {}), f: SUBSTITUTES[f][n % len(SUBSTITUTES[f])]}
            changed.append(v)
    run.write_json("changed_interface.json", changed)
    reuse = configured[:12]
    run.write_json("revoked.json", [{**c, "id": "rev-" + c["id"], "category": "revoked_mapping", "expect": {"abstain": True}} for c in reuse])
    run.write_json("cross_tenant.json", [{**c, "id": "xt-" + c["id"], "category": "cross_tenant", "expect": {"abstain": True}} for c in reuse])
    run.write_json("revoke_ids.json", [m["mapping_id"] for c in reuse for m in cfg[c["id"]]["confirmed"]])
    run.finalize(); print(run.dir); print("configured", len(configured), "changed", len(changed), "reuse", len(reuse))


if __name__ == "__main__":
    main()
