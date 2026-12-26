"""Phase 3 order benchmark against the running pilot_p1 stack. Usage: run_orders.py [--only COHORT] [--limit N] [--name NAME]
Writes one immutable run directory under artifacts/phase3/. Requires the stack built from the current source and scripts/p3_setup.py."""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time

import httpx

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "benchmarks")); sys.path.insert(0, str(ROOT / "benchmarks/phase3")); sys.path.insert(0, str(ROOT / "src")); sys.path.insert(0, str(ROOT / "scripts"))
import artifacts as A  # noqa: E402
import cases as CASES  # noqa: E402
import pilot_deploy as D  # noqa: E402
import resource_supervisor as rs  # noqa: E402
from pilot.triggers.schedule import sign  # noqa: E402

SEC = D.SECRETS  # the installation PILOT_PROJECT selects, never always the default one
env = lambda n: dict(l.strip().split("=", 1) for l in (SEC / n).read_text().splitlines() if "=" in l)
H, OP = env("harness.env"), env("operator.env")
API, ADMIN = D.url("api"), D.url("oms")
ADM = {"X-Admin-Token": H["SANDBOX_ADMIN_TOKEN"]}
KEY = {"Authorization": f"Bearer {H['API_KEY_TENANT_A']}"}
MANAGER = {"Authorization": f"Bearer {OP['INTEGRATION_KEY_TA']}"}
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED", "RECONCILIATION_REQUIRED"}
COMPOSE = ["docker", "compose", "-p", "pilot_p1", "-f", str(ROOT / "infra" / "compose" / "docker-compose.yml")]


def dc(*args: str, extra_env: dict | None = None) -> None:
    subprocess.run(COMPOSE + list(args), check=True, capture_output=True, env={**os.environ, **(extra_env or {})})


def worker(kill_plan: dict | None = None) -> None:
    extra = {"PILOT_ENABLE_TEST_HOOKS": "1", "PILOT_TEST_KILL_PLAN": json.dumps(kill_plan)} if kill_plan else {"PILOT_ENABLE_TEST_HOOKS": "0", "PILOT_TEST_KILL_PLAN": "{}"}
    dc("up", "-d", "--force-recreate", "--no-deps", "worker", extra_env=extra)


def reset(batch: list[dict]) -> None:
    httpx.post(f"{ADMIN}/admin/orders/reset", json=CASES.seed(batch), headers=ADM, timeout=60).raise_for_status()
    for c in batch:
        for f in c["faults"]:
            httpx.post(f"{ADMIN}/admin/faults", json=f, headers=ADM, timeout=30).raise_for_status()


def submit(client: httpx.Client, run_id: str, c: dict) -> str:
    r = client.post(f"{API}/v1/executions", json={"workflow_id": "sync_fulfillment", "input": {"order_id": c["order_id"]}, "idempotency_key": f"{run_id}:{c['case_id']}"}, headers=KEY)
    r.raise_for_status()
    return r.json()["id"]


def wait(client: httpx.Client, ids: list[str], timeout: float = 900) -> list[str]:
    pending, t0 = set(ids), time.time()
    while pending and time.time() - t0 < timeout:
        for e in list(pending):
            if client.get(f"{API}/v1/executions/{e}", headers=KEY).json().get("state") in TERMINAL: pending.discard(e)
        if pending: rs.pause(1)
    return sorted(pending)


def webhook_trigger(client: httpx.Client, run_id: str) -> str:
    r = client.post(f"{API}/v1/triggers", headers=MANAGER, json={"name": f"bench-{run_id[-20:].lower()}", "kind": "webhook", "workflow_id": "sync_fulfillment", "config": {"secret_ref": "WEBHOOK_ORDERS", "overlap": "queue"}})
    r.raise_for_status()
    return r.json()["id"]


def deliver(trigger_id: str, event_id: str, order_id: str) -> dict:
    body = json.dumps({"input": {"order_id": order_id}}).encode(); stamp = str(int(time.time()))
    r = httpx.post(f"{API}/v1/hooks/{trigger_id}", content=body, timeout=60, headers={"x-pilot-event-id": event_id, "x-pilot-timestamp": stamp,
                   "x-pilot-signature": sign(H["WEBHOOK_SECRET_ORDERS"], stamp, event_id, body)})
    return {"status": r.status_code, **r.json()}


def score(run: A.Run, batch: list[dict], ids: dict, tag: str) -> dict:
    scoring = ROOT / ".data" / "p3_scoring"
    shutil.rmtree(scoring, ignore_errors=True); scoring.mkdir(parents=True)
    (scoring / "cases.json").write_text(json.dumps(batch)); (scoring / "ids.json").write_text(json.dumps(ids))
    subprocess.run(COMPOSE + ["--profile", "tools", "run", "--rm", "--entrypoint", "python", "evaluator", "-m", "apps.evaluator.orders", "--cases", "/out/cases.json", "--ids", "/out/ids.json", "--out", "/out/scores.json"],
                   check=True, capture_output=True, env={**os.environ, "PILOT_SCORING_DIR": str(scoring)})
    result = json.loads((scoring / "scores.json").read_text())
    run.write_json(f"scores_{tag}.json", result)
    return result


def main() -> None:
    ap = argparse.ArgumentParser(); ap.add_argument("--only"); ap.add_argument("--limit", type=int); ap.add_argument("--name", default="orders"); ap.add_argument("--phase", default="phase4")
    a = ap.parse_args()
    allcases = CASES.build()
    if a.only: allcases = [c for c in allcases if c["cohort"] == a.only]
    if a.limit: allcases = allcases[:a.limit]
    sup = rs.Supervisor(on_breach=rs.stop_pilot_worker); sup.admit(start=True)
    run = A.Run.create(a.phase, a.name, meta={"cases": len(allcases), "evidence": "developer-authored synthetic cases; simulated applications"})
    run.write_json("cases.json", allcases)
    groups: list[tuple[str, list[dict]]] = []
    main_batch = [c for c in allcases if c["variant"] == "stable" and c["cohort"] not in ("E_crashes", "D_duplicates")]
    if main_batch: groups.append(("stable", main_batch))
    for v in ("reordered", "relabelled_fields", "relabelled_action"):
        if batch := [c for c in allcases if c["variant"] == v]: groups.append((v, batch))
    for tag in ("D_duplicates", "E_crashes"):
        if batch := [c for c in allcases if c["cohort"] == tag]: groups.append((tag, batch))
    summary: dict = {"batches": {}}
    try:
        with rs.guarded(sup, run), httpx.Client(timeout=60) as client:
            for tag, batch in groups:
                sup.admit()
                if tag == "E_crashes": worker({c["order_id"]: c["kill"] for c in batch}); time.sleep(5)
                reset(batch); t0 = time.time(); ids: dict[str, str] = {}
                if tag == "D_duplicates":
                    hook = webhook_trigger(client, run.run_id); deliveries = []
                    with cf.ThreadPoolExecutor(6) as pool:
                        for c in batch:                                   # the same event delivered three times at once
                            got = [f.result() for f in [pool.submit(deliver, hook, f"ev-{c['order_id']}", c["order_id"]) for _ in range(3)]]
                            ids[c["case_id"]] = got[0]["execution_id"]; deliveries.append({"case": c["case_id"], "responses": got})
                    unfinished = wait(client, list(ids.values()))
                    late = [deliver(hook, f"ev-{c['order_id']}", c["order_id"]) for c in batch]                     # and once more after completion
                    run.write_json("deliveries.json", {"initial": deliveries, "late": late})
                    summary["duplicates"] = {"events": len(batch), "deliveries": 4 * len(batch), "distinct_executions": len(set(ids.values())),
                                             "extra_executions": sum(len({g["execution_id"] for g in d["responses"]}) - 1 for d in deliveries) + sum(x["execution_id"] != ids[c["case_id"]] for x, c in zip(late, batch, strict=True))}
                else:
                    for c in batch: ids[c["case_id"]] = submit(client, run.run_id, c)
                    unfinished = wait(client, list(ids.values()))
                res = score(run, batch, ids, tag)
                if tag == "D_duplicates":                                  # a NEW event for an already synchronised order must be a no-op
                    again = {c["case_id"]: deliver(hook, f"ev2-{c['order_id']}", c["order_id"])["execution_id"] for c in batch[:5]}
                    wait(client, list(again.values()))
                    repeat = [{**c, "expected": {**c["expected"], "result": "already_synced"}} for c in batch[:5]]
                    r2 = score(run, repeat, again, "D_repeat")
                    summary["batches"]["D_repeat"] = {"seconds": round(time.time() - t0, 1), "global_clean": r2["global_clean"], "unfinished": []}
                summary["batches"][tag] = {"seconds": round(time.time() - t0, 1), "global_clean": res["global_clean"], "unfinished": unfinished, "cases": len(batch)}
                print(tag, summary["batches"][tag])
                if tag == "E_crashes": worker()
    finally:
        if any(c["cohort"] == "E_crashes" for c in allcases) and not sup.breached: worker()      # never restart a workload stopped for memory
        summary["resources"] = sup.report()
        run.write_json("summary.json", summary)
        run.finalize()
        print("run", run.dir)


if __name__ == "__main__":
    main()
