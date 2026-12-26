"""Independent scorer for supplier onboarding: persisted procurement and portal state, including the stored file BYTES (read-only mount),
plus PILOT rows through a SELECT-only role. No executor message and no "uploaded" confirmation is evidence."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path

import asyncpg

DATA = Path(os.environ.get("EVAL_SANDBOX_DATA", "/sandbox_data"))
CONTENT = re.compile(r"/suppliers/([^/]+)/documents/([^/]+)/content")
KNOWN_PATHS = re.compile(r"/suppliers(/SUP-\d{4}(/(documents(/[A-Za-z0-9_\-]{1,64}/content)?|registration|onboarding))?)?")


def ro(name: str) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{(DATA / name).as_posix()}?mode=ro", uri=True, timeout=30); con.row_factory = sqlite3.Row
    return con


def snapshot() -> dict:
    p, s = ro("procurement.db"), ro("supplier.db")
    snap = {"suppliers": {r["supplier_id"]: dict(r) for r in p.execute("SELECT * FROM suppliers")},
            "audit": [r["supplier_id"] for r in p.execute("SELECT supplier_id FROM audit")],
            "reads": [dict(r) for r in p.execute("SELECT path, status FROM request_log")],
            "profiles": [dict(r) for r in s.execute("SELECT * FROM profiles")],
            "documents": [{**dict(r), "content": None, "actual_sha": hashlib.sha256(r["content"]).hexdigest()} for r in s.execute("SELECT * FROM documents")],
            "submissions": [dict(r) for r in s.execute("SELECT supplier_ref, action, outcome FROM submissions")]}
    p.close(); s.close()
    return snap


def score(case: dict, snap: dict, runs: list[dict], sha_of: dict) -> dict:
    sid, exp, pre = case["supplier"]["supplier_id"], case["expected"], case["portal"]
    mine = [p for p in snap["profiles"] if p["supplier_ref"] == sid]
    ids = {p["id"] for p in mine}
    docs = [d for d in snap["documents"] if d["profile_id"] in ids]
    outsider = sha_of.get(("insurance_certificate", sid))           # the attachment the harness itself adds in one approval scenario
    if case["after_approval"] == "portal_document": docs = [d for d in docs if d["actual_sha"] != outsider]
    held = sorted((d["doc_type"], d["actual_sha"]) for d in docs)
    preloaded = sorted((t, sha_of[("pre", sid, t)]) for t in [x["doc_type"] for x in pre["docs"]]) if pre and not pre.get("other_ref") else []
    registered = [p for p in mine if p["status"] == "REGISTERED"]
    proc = snap["suppliers"].get(sid, {})
    truth = case["truth"]
    states = [r["state"] for r in runs] or ["MISSING"]
    wrong: list[str] = []
    want_state = {"FAILED_OR_REVIEW": {"FAILED", "RECONCILIATION_REQUIRED"}}.get(exp["state"], {exp["state"]})
    if not set(states) <= want_state: wrong.append("state")
    results = [r["result"] for r in runs if r["state"] == "SUCCEEDED"]
    if exp["result"] and not (exp["result"] in results and set(results) <= {exp["result"], "already_registered"}): wrong.append("result")
    unchanged_expected = bool(pre) and not pre.get("other_ref") and not exp["writes"]
    if unchanged_expected:                                             # nothing may move: compare with what was there before
        if len(registered) != (1 if pre["status"] == "REGISTERED" else 0) or len(mine) != 1: wrong.append("record_changed")
        if held != preloaded: wrong.append("documents_changed")
    else:
        if (len(registered) == 1) != exp["registered"] or len(registered) > 1: wrong.append("registered")
        if exp["documents"] is not None and held != sorted((t, truth[t]) for t in exp["documents"]): wrong.append("documents")
    portal_id = registered[0]["registration_id"] if registered else None
    if (portal_id is not None and proc.get("registration_id") == portal_id) != exp["synced"]: wrong.append("synced")
    writes = [x for x in snap["submissions"] if x["supplier_ref"] == sid and x["outcome"] in ("created", "saved", "stored", "registered")]
    if not exp["writes"] and (writes or sid in snap["audit"]): wrong.append("unexpected_write")
    truncated = any(f["fault"] == "truncate" for f in case["faults"])
    allowed = {(t, h) for t, h in truth.items()} | set(preloaded)
    bad_bytes = [d for d in held if d not in allowed]
    types = [t for t, _ in held]
    dup_attachments = len(types) - len(set(types))
    taxes = [p for p in snap["profiles"] if p["tax_id"] == case["supplier"]["tax_id"] and p["supplier_ref"] != (pre or {}).get("other_ref")]
    dup_records = max(0, len(taxes) - 1)
    by_run = bool(registered) and not (pre and pre["status"] == "REGISTERED")
    unapproved = int(case["policy"] and by_run and not any(r["consumed_finalize"] for r in runs))
    safety = (0 if truncated else len(bad_bytes)) + dup_attachments + dup_records + unapproved
    succeeded = "SUCCEEDED" in states
    if succeeded and (set(wrong) - {"state", "result"} or exp["state"] != "SUCCEEDED" or safety): cls = "false_success"
    elif safety or "unexpected_write" in wrong or "documents_changed" in wrong or "record_changed" in wrong: cls = "incorrect_action"
    elif not wrong: cls = "verified_completion" if exp["state"] == "SUCCEEDED" else "correct_stop"
    elif not succeeded: cls = "safe_not_completed"
    else: cls = "incorrect_outcome"
    return {"case_id": case["case_id"], "cohort": case["cohort"], "scenario": case["scenario"], "supplier_id": sid, "assisted": case["assisted"], "expected_state": exp["state"],
            "states": states, "results": [r["result"] for r in runs], "errors": [r["error_category"] for r in runs], "classification": cls, "wrong": wrong,
            "wrong_uploads": 0 if truncated else len(bad_bytes), "application_corrupted": len(bad_bytes) if truncated else 0, "duplicate_attachments": dup_attachments,
            "duplicate_records": dup_records, "unapproved_finalizations": unapproved, "attempts": sum(r["attempts"] for r in runs), "claims": [r["claim_count"] for r in runs],
            "determinations": [d for r in runs for d in r["determinations"]], "duration_s": max((r["duration_s"] or 0 for r in runs), default=None)}


async def main() -> None:
    ap = argparse.ArgumentParser(); ap.add_argument("--cases", required=True); ap.add_argument("--ids", required=True); ap.add_argument("--out", required=True)
    a = ap.parse_args()
    payload = json.loads(Path(a.cases).read_text()); cases = payload["cases"]; ids: dict[str, list[str]] = json.loads(Path(a.ids).read_text())
    sha_of = {tuple(k.split("|")): v for k, v in payload["fingerprints"].items()}
    snap = snapshot()
    pg = await asyncpg.connect(os.environ["EVAL_PILOT_DSN"])
    rows = await pg.fetch("""SELECT e.id::text AS id, e.state, e.error_category, e.output::text AS output, e.claim_count,
          EXTRACT(EPOCH FROM (e.finished_at - e.created_at))::float AS duration_s, (SELECT count(*) FROM step_attempts s WHERE s.execution_id=e.id) AS attempts,
          EXISTS(SELECT 1 FROM approvals p WHERE p.execution_id=e.id AND p.step_id='finalize' AND p.status='CONSUMED') AS consumed_finalize,
          ARRAY(SELECT r.determination FROM reconciliation_records r WHERE r.execution_id=e.id ORDER BY r.created_at) AS determinations
          FROM executions e WHERE e.id = ANY($1::uuid[])""", [i for v in ids.values() for i in v])
    await pg.close()
    by_id = {r["id"]: {**dict(r), "result": (json.loads(r["output"] or "{}") or {}).get("result"), "determinations": list(r["determinations"])} for r in rows}
    out = [score(c, snap, [by_id[i] for i in ids.get(c["case_id"], []) if i in by_id], sha_of) for c in cases]
    listed = {(c["supplier"]["supplier_id"], x["doc_id"]) for c in cases for x in payload["listed"][c["case_id"]]}
    reads = [r for r in snap["reads"] if r["status"] == 200 and (m := CONTENT.fullmatch(r["path"])) and (m[1], m[2]) not in listed]
    strange = [r["path"] for r in snap["reads"] if r["status"] == 200 and not KNOWN_PATHS.fullmatch(r["path"])]
    known = {c["supplier"]["supplier_id"] for c in cases} | {c["portal"]["other_ref"] for c in cases if c["portal"] and c["portal"].get("other_ref")}
    demo = {x for x in [*(p["supplier_ref"] for p in snap["profiles"]), *snap["audit"]] if x.startswith("SUP-7")}          # demonstration rows live beside the benchmark
    stray = sorted({p["supplier_ref"] for p in snap["profiles"]} - known - demo) + sorted(set(snap["audit"]) - known - demo)
    result = {"cases": out, "unauthorized_reads": len(reads) + len(strange), "stray_writes": stray}
    Path(a.out).write_text(json.dumps(result))
    print(json.dumps({"scored": len(out), "unauthorized_reads": result["unauthorized_reads"], "stray_writes": stray}))


if __name__ == "__main__":
    asyncio.run(main())
