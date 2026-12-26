"""MODE B: SIMULATED operator confirmations (no real person approved anything). For each Mode A workflow that did not complete, the script reads the mapping
requests that execution produced, picks the control a person reading the page would pick (ground truth = the page generator's hidden tokens, used ONLY here)
and confirms it through the authenticated API with the operator identity. It records the configuration effort.
python benchmarks/phase2c/simulated_operator.py --modeA artifacts/phase2c/<run>"""
from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / p) for p in ("benchmarks", "benchmarks/phase2c", "benchmarks/phase2", "benchmarks/phase2b", "src")]
import httpx
from playwright.async_api import async_playwright

import artifacts
from diagnose import truth_and_obs
from pilot.resolution.mapping import canonical_field, descriptor
from pilot.resolution.models import TargetSpec
from specs import spec_for
from variants import FIELDS

API = "http://127.0.0.1:47200"
LOGICAL = {(canonical_field(s), s.action): k for k in ["field:" + f for f in FIELDS] + ["action:submit"] for s in [TargetSpec.model_validate(spec_for(k, "connector"))]}


def operator_key(tenant: str = "ta") -> str:
    env = dict(line.split("=", 1) for line in (ROOT / "infra/compose/secrets/operator.env").read_text().splitlines() if "=" in line)
    return env[f"OPERATOR_KEY_{tenant.upper()}"]


async def main() -> None:
    ap = argparse.ArgumentParser(); ap.add_argument("--modeA", required=True); ap.add_argument("--cases", default="benchmarks/phase2b/cohorts/newcal.json")
    ap.add_argument("--earlier-run", default="", help="run of the same cases whose still-open requests deduplicated this run's"); a = ap.parse_args()
    cases = {c["id"]: c for c in json.loads(pathlib.Path(a.cases).read_text())}
    rows = [json.loads(line) for line in (pathlib.Path(a.modeA) / "scored_rows.jsonl").read_text().splitlines()]
    failed = [r for r in rows if r["supported"] and (r["score"] or {}).get("classification") != "true_success"]
    earlier: dict[str, str] = {}
    if a.earlier_run:
        earlier = {r["case"]: r.get("execution_id") for r in map(json.loads, (pathlib.Path(a.earlier_run) / "rows.jsonl").read_text().splitlines())}
    run = artifacts.Run.create("phase2c", "modeB-simulated-operator", meta={"modeA": a.modeA, "earlier_run": a.earlier_run, "confirmations": "SIMULATED"})
    api = httpx.Client(base_url=API, headers={"Authorization": f"Bearer {operator_key()}"}, timeout=30)
    requests = api.get("/v1/mapping-requests").json()
    by_exec: dict[str, list] = {}
    for r in requests: by_exec.setdefault(r["execution_id"], []).append(r)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True); page = await browser.new_page()
        for row in failed:
            _, truth = await truth_and_obs(page, cases[row["case"]])
            entry = {"case": row["case"], "category": cases[row["case"]]["category"], "requests": 0, "candidates_shown": 0, "confirmed": [], "unmappable": [], "not_needed_by_truth": 0}
            for req in by_exec.get(row["execution_id"], []) + by_exec.get(earlier.get(row["case"]), []):
                entry["requests"] += 1; entry["candidates_shown"] += len(req["candidates"])
                t = truth.get(LOGICAL[(req["canonical_field"], req["action"])])
                pick = [c for c in req["candidates"] if t is not None and c["descriptor"] == descriptor(t)]
                why = "the right control was not offered" if not pick else (pick[0]["refused"] or ("indistinguishable controls" if len(pick) > 1 else ""))
                if not why:
                    p = api.post(f"/v1/mapping-requests/{req['id']}/propose", json={"candidate": pick[0]["index"]})
                    c = api.post(f"/v1/mappings/{p.json()['id']}/confirm", json={}) if p.is_success else p
                    if c.is_success: entry["confirmed"].append({"field": req["canonical_field"], "action": req["action"], "label": pick[0]["label"], "mapping_id": c.json()["id"]}); continue
                    why = f"API {c.status_code}: {c.json().get('detail')}"
                api.post(f"/v1/mapping-requests/{req['id']}/reject")
                entry["unmappable"].append({"field": req["canonical_field"], "why": why})
            run.append_row("rows.jsonl", entry)
        await browser.close()
    es = run.rows("rows.jsonl")
    summary = {"confirmations_are": "SIMULATED", "interfaces_needing_configuration": len(es), "mapping_requests": sum(e["requests"] for e in es), "confirmed_mappings": sum(len(e["confirmed"]) for e in es),
               "rejected_requests": sum(len(e["unmappable"]) for e in es), "interfaces_fully_configured": sum(1 for e in es if e["requests"] and not e["unmappable"]),
               "interfaces_without_any_request": sum(1 for e in es if not e["requests"]), "confirmations_per_interface": round(sum(len(e["confirmed"]) for e in es) / max(1, len(es)), 2),
               "max_confirmations_one_interface": max((len(e["confirmed"]) for e in es), default=0), "candidates_shown": sum(e["candidates_shown"] for e in es),
               "unmappable_reasons": sorted({u["why"] for e in es for u in e["unmappable"]})}
    run.write_json("summary.json", summary); run.finalize(); print(run.dir); print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
