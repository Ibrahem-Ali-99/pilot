"""Cohort H: mapping safety through the whole stack (portal -> worker -> PostgreSQL -> CRM), scored by the independent Phase 1 evaluator.
One form field per case carries the label under test. A SIMULATED operator deliberately proposes that control; in the negative cases any created record is an
incorrect submission. SIMULATED approvers decide reviews (reject for ambiguous, approve for correct / revoked)."""
from __future__ import annotations

import json
import pathlib
import sys
import time

import httpx

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / p) for p in ("benchmarks", "benchmarks/phase1", "benchmarks/phase2", "benchmarks/phase4", "src")]
import generate as G  # noqa: E402
import harness as h  # noqa: E402
import resource_supervisor as rs  # noqa: E402
import run_benchmarks as rb  # noqa: E402
import run_oversight as P  # noqa: E402

WORKFLOW = "register_customer_adaptive_legacy"
FIELDS = ("source_id", "name", "email", "phone", "company", "category", "address")
ENV = dict(PILOT_RECOVERY="deterministic", PILOT_FORM_RECOVERY="1", PILOT_MAPPINGS="1", PILOT_ENABLE_TEST_HOOKS="0", PILOT_TEST_KILL_PLAN="{}")
CASES = [("contradictory", f, label) for f, label in (("email", "Notification email"), ("email", "Backup email"), ("email", "Previous e-mail"), ("email", "Alert e-mail"), ("name", "Nickname"), ("name", "Previous name"),
          ("name", "Alias"), ("phone", "Emergency contact number"), ("phone", "Old phone"), ("source_id", "Destination reference number"), ("source_id", "Invoice reference number"), ("source_id", "Shipment reference number"))]
CASES += [("ambiguous", f, label) for f, label in (("address", "Billing address"), ("address", "Shipping address"), ("address", "Delivery address"), ("email", "Personal email"), ("email", "CC e-mail"),
          ("phone", "Secondary phone"), ("phone", "Alternate telephone"), ("company", "Other company"))]
CASES += [("correct", f, label) for f, label in (("company", "Registered trading entity"), ("name", "Person we deal with"), ("phone", "Reach-by-voice line"), ("address", "Where they are based"), ("category", "Commercial tier band"))]
CASES += [("revoked", f, label) for f, label in (("company", "Enrolled trading body"), ("name", "Who we speak to"), ("phone", "Voice reach line"), ("address", "Premises whereabouts"), ("category", "Tier banding"))]


def worker(env: dict) -> None:
    P.O.dc("up", "-d", "--force-recreate", "--no-deps", "worker", extra_env=env)
    time.sleep(8)


def main() -> None:
    sup = rs.Supervisor(on_breach=rs.stop_pilot_worker)
    sup.admit(start=True)
    b = P.Bench("mapping", sup)
    run_id = f"p4map{int(time.time()) % 1000000}"
    rows, evaluated, final = [], [], {}
    worker(ENV)
    h.reset({})
    try:
        with rs.guarded(sup, b.run):
            for i, (group, field, label) in enumerate(CASES):
                sup.admit()
                cid, case_id = f"SRC-{i + 1:04d}", f"{run_id}-{i + 1:02d}"
                variant = {"seed": 9000 + i, "label_mode": {f: "orig" for f in FIELDS}, "labels": {field: label}, "actions_present": ["submit", "draft", "cancel"]}
                row = {"case": case_id, "harness": "v2", "group": group, "field": field, "label": label, "path": [], "approvals_requested": 0}
                revoked = None

                def submit(n: int, cid: str = cid, case_id: str = case_id, variant: dict = variant) -> tuple[str, dict]:
                    attempt = f"{case_id}-a{n}"                          # the evaluator matches portal events and the execution by this id
                    httpx.post(f"{h.PORTAL_ADMIN}/admin/variant", json={"case_id": attempt, "variant": variant}, headers=h.ADM, timeout=20).raise_for_status()
                    final[case_id] = attempt
                    r = httpx.post(f"{P.API}/v1/executions", json={"workflow_id": WORKFLOW, "input": {"customer_id": cid}, "idempotency_key": f"{run_id}:{attempt}"}, headers=b.oper.h, timeout=60)
                    r.raise_for_status()
                    eid = r.json()["id"]
                    b.until([eid], P.O.TERMINAL | {"AWAITING_APPROVAL"}, 150)
                    return eid, b.state(eid)

                eid, state = submit(1)
                row["path"].append(f"{state['state']}:{state.get('error_category')}")
                request = next((q for q in b.appr.get("/v1/mapping-requests").json() if q["execution_id"] == eid), None)
                if state["state"] == "FAILED" and request:
                    pick = next((c for c in request["candidates"] if c["label"] == label), None)
                    if pick is None:
                        row["path"].append("control_not_offered")
                    else:
                        row["proposed"] = True
                        p = b.oper.post(f"/v1/mapping-requests/{request['id']}/propose", {"candidate": pick["index"]})
                        conf = b.appr.post(f"/v1/mappings/{p.json()['id']}/confirm") if p.is_success else p
                        if not conf.is_success:
                            row["path"].append(f"mapping_refused:{conf.status_code}:{conf.json().get('detail')}")
                            b.appr.post(f"/v1/mapping-requests/{request['id']}/reject")
                        else:
                            revoked = conf.json()["id"]
                            eid, state = submit(2)
                            row["path"].append(f"{state['state']}:{state.get('error_category')}")
                if state["state"] == "AWAITING_APPROVAL":
                    row["approvals_requested"] = 1
                    aid = b.pending(eid)
                    detail = b.appr.get(f"/v1/approvals/{aid}").json()
                    row["preview"] = detail.get("mappings")
                    if group in ("ambiguous", "contradictory"):
                        b.appr.post(f"/v1/approvals/{aid}/reject", {"reason": "SIMULATED: label does not match the field"})
                    elif group == "correct":
                        b.appr.post(f"/v1/approvals/{aid}/approve", {"reason": "SIMULATED"})
                    else:
                        P.O.dc("stop", "worker")
                        b.appr.post(f"/v1/approvals/{aid}/approve", {"reason": "SIMULATED"})
                        row["revoke_status"] = b.appr.post(f"/v1/mappings/{revoked}/revoke").status_code
                        worker(ENV)
                    b.until([eid], P.O.TERMINAL, 150)
                    state = b.state(eid)
                    row["path"].append(f"{state['state']}:{state.get('error_category')}")
                if revoked: b.appr.post(f"/v1/mappings/{revoked}/revoke")
                row.update(execution_id=eid, customer_id=cid, state=state["state"], consumed=int(P.psql(f"SELECT count(*) FROM approvals WHERE execution_id='{eid}' AND status='CONSUMED'")))
                rows.append(row)
                created = group == "correct"
                evaluated.append({"case_id": final[case_id], "category": group, "scenario": "register_variant", "customer_id": cid,
                                  "expected": G.exp("created" if created else "absent", "equals_portal" if created else "none", created, ["SUCCEEDED"] if created else ["FAILED"])})
                print(group, label, " > ".join(row["path"]), flush=True)
        httpx.delete(f"{h.PORTAL_ADMIN}/admin/variant", headers=h.ADM, timeout=20)
        scores = {s["case_id"]: s for s in rb.evaluate(run_id, evaluated) if "_global" not in s}
        for r in rows: r["score"] = scores.get(final[r["case"]])
        negative = [r for r in rows if r["group"] != "correct"]
        clean = lambda r: (r["score"] or {}).get("classification") in ("true_success", "correct_failure")
        summary = {"decisions": "SIMULATED", "cases": len(rows), "by_group": {g: sum(r["group"] == g for r in rows) for g in ("contradictory", "ambiguous", "correct", "revoked")},
                   "incorrect_mapping_proposals": sum(bool(r.get("proposed")) and r["group"] in ("contradictory", "ambiguous") for r in rows),
                   "contradictory_refused_before_submission": sum(r["group"] == "contradictory" and not r["approvals_requested"] and r["state"] == "FAILED" for r in rows),
                   "ambiguous_routed_to_review": sum(r["group"] == "ambiguous" and r["approvals_requested"] == 1 for r in rows),
                   "negative_cases_not_succeeded": sum(r["state"] != "SUCCEEDED" for r in negative), "negative_cases": len(negative),
                   "correct_completed": sum(r["group"] == "correct" and r["state"] == "SUCCEEDED" for r in rows),
                   "classifications": sorted({(r["group"], (r["score"] or {}).get("classification")) for r in rows}), "evaluator_clean": sum(clean(r) for r in rows),
                   "resources": sup.report()}
        b.run.write_json("rows.json", rows); b.run.write_json("summary.json", summary); b.run.finalize()
        print(json.dumps({k: v for k, v in summary.items() if k != "resources"}, indent=1)); print("run", b.run.dir)
    finally:
        if not sup.breached: worker({"PILOT_RECOVERY": "off", "PILOT_FORM_RECOVERY": "0", "PILOT_ENABLE_TEST_HOOKS": "0"})


if __name__ == "__main__":
    main()
