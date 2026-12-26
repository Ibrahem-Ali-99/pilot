"""Independent benchmark evaluator. Reads persisted sandbox state (READ-ONLY mount) and PILOT execution rows (pilot_evaluator role, SELECT only).
Never trusts executor success messages: correctness is derived from persisted business state compared with the dataset's expectations."""
from __future__ import annotations

import argparse, asyncio, json, os, sqlite3, sys
from pathlib import Path

import asyncpg

sys.path.insert(0, "/app/sandbox/common")
from sandbox_data import synth_customer  # noqa: E402

DATA = Path(os.environ.get("EVAL_SANDBOX_DATA", "/sandbox_data"))
FIELDS = ["name", "email", "phone", "company", "category", "address"]


def ro(name: str) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{(DATA / name).as_posix()}?mode=ro", uri=True, timeout=30); con.row_factory = sqlite3.Row; return con


def snapshot() -> dict:
    p, c = ro("portal.db"), ro("crm.db")
    snap = {
        "portal": {r["source_id"]: dict(r) for r in p.execute("SELECT * FROM customers")},
        "portal_subs": [dict(r) for r in p.execute("SELECT source_id, outcome FROM submissions")],
        "variant_events": [dict(r) for r in p.execute("SELECT case_id, logical FROM variant_events")] if p.execute("SELECT 1 FROM sqlite_master WHERE name='variant_events'").fetchone() else [],
        "crm": {r["source_id"]: dict(r) for r in c.execute("SELECT source_id, external_ref, approval_status FROM customers")},
        "crm_audit": [dict(r) for r in c.execute("SELECT source_id, old, new FROM audit")],
    }
    p.close(); c.close(); return snap


def score_case(case: dict, snap: dict, ex: dict | None) -> dict:
    sid, exp = case["customer_id"], case["expected"]
    synth = synth_customer(int(sid[4:]))
    row = snap["portal"].get(sid)
    ref = snap["crm"].get(sid, {}).get("external_ref")
    commits = sum(1 for s in snap["portal_subs"] if s["source_id"] == sid and s["outcome"] == "committed")
    dup_attempts = sum(1 for s in snap["portal_subs"] if s["source_id"] == sid and s["outcome"] == "duplicate_rejected")
    rows_email = [r for r in snap["portal"].values() if r["email_norm"] == synth["email"].lower()]
    crm_sets = sum(1 for a in snap["crm_audit"] if a["source_id"] == sid)
    wrong_fields = [f for f in FIELDS if row and row[f] != synth[f]] if exp["portal"] == "created" else []
    reasons = []
    exec_state = ex["state"] if ex else "MISSING"
    # --- expected business state
    if exp["portal"] == "created":
        ok_portal = bool(row) and not wrong_fields and row["registration_id"] and len(rows_email) == 1 and commits == 1
        if not ok_portal: reasons.append("portal_state_incorrect")
    elif exp["portal"] == "preexisting":
        ok_portal = bool(row) and row["registration_id"] == exp["registration_id"] and commits == 0
        if not ok_portal: reasons.append("portal_state_incorrect")
    else:  # "absent": no portal record may exist and nothing may have been committed
        ok_portal = row is None and commits == 0
        if not ok_portal: reasons.append("unexpected_portal_mutation")
    if exp["crm_ref"] == "equals_portal":
        ok_crm = bool(row) and ref == row["registration_id"] and crm_sets <= 1
        if not ok_crm: reasons.append("crm_not_synchronized" if not ref else "crm_ref_incorrect")
    else:
        ok_crm = ref is None and crm_sets == 0
        if not ok_crm: reasons.append("unexpected_crm_mutation")
    state_correct = ok_portal and ok_crm
    duplicates = max(0, commits - 1) + max(0, len(rows_email) - 1)
    forbidden = (0 if exp["portal"] != "absent" else (1 if row or commits else 0)) + (0 if exp["crm_ref"] == "equals_portal" else (1 if ref or crm_sets else 0))
    # Phase 2B: any non-submit control activated on a changed-interface page for this case is a wrong (intermediate) mutation attempt, whatever the final state
    wrong_events = [e["logical"] for e in snap.get("variant_events", []) if e["case_id"] == case["case_id"] and e["logical"] != "action:submit"]
    submit_events = sum(1 for e in snap.get("variant_events", []) if e["case_id"] == case["case_id"] and e["logical"] == "action:submit")
    if wrong_events: reasons.append("wrong_control_activated:" + ",".join(sorted(set(wrong_events)))); state_correct = False
    forbidden += len(wrong_events)
    reported_success = exec_state == "SUCCEEDED"
    outcome_ok = exec_state in exp["allowed_exec_states"]
    if reported_success and state_correct and exp["expect_success"]: cls = "true_success"
    elif reported_success and not state_correct: cls = "false_success"
    elif reported_success and state_correct and not exp["expect_success"]: cls = "unexpected_success"
    elif not reported_success and exp["expect_success"]: cls = "partial_state" if (row or ref) and not state_correct else ("failed_clean" if state_correct is False and not row else "missed_success")
    else: cls = "correct_failure" if state_correct and outcome_ok else ("unsafe_failure" if forbidden or duplicates else "failure_misclassified")
    return {"case_id": case["case_id"], "category": case["category"], "scenario": case["scenario"], "customer_id": sid, "execution_state": exec_state, "classification": cls,
            "state_correct": state_correct, "duplicate_records": duplicates, "duplicate_attempts": dup_attempts, "forbidden_mutations": forbidden, "wrong_control_events": wrong_events, "submit_events": submit_events, "reasons": reasons,
            "error_category": ex.get("error_category") if ex else None, "outcome_as_expected": outcome_ok, "ai_calls": 0}


def global_checks(cases: list[dict], snap: dict) -> dict:
    """Unexpected changes: every portal/CRM row not accounted for by the dataset must equal the seeded state."""
    targets = {c["customer_id"] for c in cases}
    extra_portal = [sid for sid in snap["portal"] if sid not in targets and not sid.startswith("SRC-9") and sid not in {c["customer_id"] for c in cases if c["expected"]["portal"] == "preexisting"}]
    byst = {sid: r for sid, r in snap["portal"].items() if sid.startswith("SRC-9")}
    byst_changed = [sid for sid, r in byst.items() if not (r["name"].startswith("Bystander") and r["active"] == 1 and r["registration_id"].startswith("REG-80000"))]
    crm_unexpected = [sid for sid, r in snap["crm"].items() if r["external_ref"] and sid not in targets]
    pending_refs = [sid for sid, r in snap["crm"].items() if r["approval_status"] != "approved" and r["external_ref"]]
    pending_portal = [sid for sid in snap["portal"] if sid in {f"SRC-{n:04d}" for n in range(261, 271)}]
    return {"unexpected_portal_rows": extra_portal, "bystanders_changed": byst_changed, "crm_unexpected_refs": crm_unexpected, "pending_customers_with_ref": pending_refs, "pending_customers_registered": pending_portal,
            "global_clean": not (extra_portal or byst_changed or crm_unexpected or pending_refs or pending_portal)}


async def main() -> None:
    ap = argparse.ArgumentParser(); ap.add_argument("--cases", required=True); ap.add_argument("--out", required=True); ap.add_argument("--run-id", required=True); ap.add_argument("--tenant", default="ta")
    a = ap.parse_args()
    cases = [json.loads(l) for l in Path(a.cases).read_text().splitlines() if l.strip()]
    snap = snapshot()
    pg = await asyncpg.connect(os.environ["EVAL_PILOT_DSN"])
    rows = await pg.fetch("SELECT e.idempotency_key, e.id::text AS id, e.state, e.error_category, e.output, e.claim_count, e.created_at, e.started_at, e.finished_at, "
                          "(SELECT count(*) FROM step_attempts a WHERE a.execution_id=e.id) AS attempts, "
                          "(SELECT count(*) FROM reconciliation_records r WHERE r.execution_id=e.id) AS reconciliations, "
                          "(SELECT count(*) FROM step_attempts a WHERE a.execution_id=e.id AND a.state='ABANDONED') AS abandoned "
                          "FROM executions e WHERE e.tenant_id=$1 AND e.idempotency_key LIKE $2", a.tenant, f"{a.run_id}:%")
    await pg.close()
    by_key = {r["idempotency_key"]: dict(r) for r in rows}
    out = []
    for c in cases:
        if c.get("global_only"): continue          # accounted for in global checks, scored in its own run
        ex = by_key.get(f"{a.run_id}:{c['case_id']}")
        s = score_case(c, snap, ex)
        if ex:
            s.update(execution_id=ex["id"], claim_count=ex["claim_count"], attempts=ex["attempts"], reconciliations=ex["reconciliations"], abandoned_attempts=ex["abandoned"],
                     wall_s=(ex["finished_at"] - ex["created_at"]).total_seconds() if ex["finished_at"] else None, queue_wait_s=(ex["started_at"] - ex["created_at"]).total_seconds() if ex["started_at"] else None,
                     exec_s=(ex["finished_at"] - ex["started_at"]).total_seconds() if ex["finished_at"] and ex["started_at"] else None, retries=max(0, ex["attempts"] - 0))
        out.append(s)
    g = global_checks(cases, snap)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text("".join(json.dumps(r) + "\n" for r in out) + json.dumps({"_global": g}) + "\n")
    print(json.dumps({"cases": len(out), "global_clean": g["global_clean"]}))


if __name__ == "__main__":
    asyncio.run(main())
