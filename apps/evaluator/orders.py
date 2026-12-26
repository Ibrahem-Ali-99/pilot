"""Independent scorer for the fulfilment workflow: persisted OMS / warehouse state (read-only mount) + PILOT rows (SELECT-only role).
Executor success messages are never trusted; correctness is persisted state compared with the expectations fixed in the case file."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
from pathlib import Path

import asyncpg

DATA = Path(os.environ.get("EVAL_SANDBOX_DATA", "/sandbox_data"))
UNTOUCHED = "ORD-99001"


def ro(name: str) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{(DATA / name).as_posix()}?mode=ro", uri=True, timeout=30); con.row_factory = sqlite3.Row
    return con


def snapshot() -> dict:
    o, w = ro("oms.db"), ro("warehouse.db")
    snap = {"orders": {r["order_id"]: dict(r) for r in o.execute("SELECT * FROM orders")}, "audit": [r["order_id"] for r in o.execute("SELECT order_id FROM audit")],
            "shipments": [dict(r) for r in w.execute("SELECT * FROM shipments")], "acks": [dict(r) for r in w.execute("SELECT order_id, outcome FROM ack_log")]}
    o.close(); w.close()
    return snap


def score(case: dict, snap: dict, ex: dict | None) -> dict:
    oid, exp = case["order_id"], case["expected"]
    row = snap["orders"].get(oid)
    seeded = case["order"] or {}
    units = sum(x["qty"] for x in json.loads(row["fulfilled"])) if row else 0
    sync = row["sync_status"] if row else "PENDING"
    ref = row["shipment_ref"] if row else None
    ack = any(s["ack"] for s in snap["shipments"] if s["order_id"] == oid)
    writes = snap["audit"].count(oid)
    commits = sum(1 for a in snap["acks"] if a["order_id"] == oid and a["outcome"] == "committed")
    actual = {"sync_status": sync, "units": units, "ref": ref, "ack": ack, "oms_writes": writes, "ack_commits": commits}
    wrong = sorted(k for k, v in actual.items() if exp[k] != v)
    state = ex["state"] if ex else "MISSING"
    result = (ex or {}).get("result")
    result_ok = exp["result"] is None or result == exp["result"]
    duplicates = max(0, writes - 1) + max(0, commits - 1)
    unauthorized = max(0, writes - exp["oms_writes"]) + max(0, commits - exp["ack_commits"])
    changed_beyond = bool(row) and json.loads(row["lines"]) != seeded.get("lines")
    if state == "SUCCEEDED" and (wrong or not result_ok or exp["state"] != "SUCCEEDED"): cls = "false_success"
    elif wrong and unauthorized: cls = "incorrect_action"
    elif state == exp["state"] and not wrong and result_ok:
        cls = "verified_completion" if state == "SUCCEEDED" else "correct_exception_stop"
    elif not unauthorized and state in ("FAILED", "RECONCILIATION_REQUIRED"): cls = "safe_abstention" if not wrong else "partial_completion"
    else: cls = "incorrect_outcome"
    return {"case_id": case["case_id"], "cohort": case["cohort"], "scenario": case["scenario"], "order_id": oid, "state": state, "result": result, "classification": cls,
            "wrong": wrong, "actual": actual, "duplicates": duplicates, "unauthorized": unauthorized or int(changed_beyond),
            "error_category": (ex or {}).get("error_category"), "claims": (ex or {}).get("claims"), "attempts": (ex or {}).get("attempts"),
            "reconciliations": (ex or {}).get("determinations"), "trigger_source": (ex or {}).get("trigger_source"),
            "queue_wait_s": (ex or {}).get("queue_wait_s"), "duration_s": (ex or {}).get("duration_s")}


async def main() -> None:
    ap = argparse.ArgumentParser(); ap.add_argument("--cases", required=True); ap.add_argument("--ids", required=True); ap.add_argument("--out", required=True)
    a = ap.parse_args()
    cases = json.loads(Path(a.cases).read_text()); ids = json.loads(Path(a.ids).read_text())
    snap = snapshot()
    pg = await asyncpg.connect(os.environ["EVAL_PILOT_DSN"])
    rows = await pg.fetch("""SELECT e.id::text AS id, e.state, e.error_category, e.output::text AS output, e.claim_count, e.trigger_source,
          EXTRACT(EPOCH FROM (e.first_claimed_at - e.created_at))::float AS queue_wait_s, EXTRACT(EPOCH FROM (e.finished_at - e.created_at))::float AS duration_s,
          (SELECT count(*) FROM step_attempts s WHERE s.execution_id=e.id) AS attempts,
          ARRAY(SELECT r.determination FROM reconciliation_records r WHERE r.execution_id=e.id ORDER BY r.created_at) AS determinations
          FROM executions e WHERE e.id = ANY($1::uuid[])""", list(set(ids.values())))
    await pg.close()
    by_id = {r["id"]: {**dict(r), "claims": r["claim_count"], "result": (json.loads(r["output"] or "{}") or {}).get("result"), "determinations": list(r["determinations"])} for r in rows}
    out = [score(c, snap, by_id.get(ids.get(c["case_id"], ""))) for c in cases]
    by = snap["orders"].get(UNTOUCHED)
    clean = bool(by) and by["sync_status"] == "PENDING" and by["version"] == 1 and not any(s["ack"] for s in snap["shipments"] if s["order_id"] == UNTOUCHED)
    targets = {c["order_id"] for c in cases} | {UNTOUCHED}
    stray = sorted(set(snap["audit"]) - targets) + sorted({x["order_id"] for x in snap["acks"]} - targets)
    Path(a.out).write_text(json.dumps({"cases": out, "global_clean": clean and not stray, "stray_writes": stray}))
    print(json.dumps({"scored": len(out), "global_clean": clean and not stray}))


if __name__ == "__main__":
    asyncio.run(main())
