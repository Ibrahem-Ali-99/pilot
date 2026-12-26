"""Safeguards for long benchmark runs.

usage: run_guard.py run --name X --expect SECONDS -- python benchmarks/...   (supervise one run)
       run_guard.py status                                                  (unfinished executions)
       run_guard.py release                                                 (cancel them through the API; history stays)

A supervised run does not start while an execution is unfinished. It is stopped and marked INVALID when work is waiting and nothing is
claimed or finished for five minutes, or after twice the expected duration. Diagnostics are saved either way."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "benchmarks"), str(ROOT / "benchmarks/phase4"), str(ROOT / "scripts")]

STALL_S, MAX_TIMEOUTS_IN_A_ROW = 300, 3
TERMINAL = "('SUCCEEDED','FAILED','CANCELLED')"
# waiting = could be worked on now; rows parked behind a person (approval, review) are not waiting for the worker
WAITING = """select count(*) from executions x where (x.state = 'RUNNING' or (x.state in ('PENDING','RETRY_WAIT') and x.next_run_at <= now()))
  and not exists (select 1 from executions h where h.tenant_id=x.tenant_id and h.workflow_id=x.workflow_id and h.business_key=x.business_key
                  and h.id<>x.id and h.state in ('AWAITING_APPROVAL','RECONCILIATION_REQUIRED'))"""
PROGRESS = """select count(*) from execution_events where event_type in ('EXECUTION_CLAIMED','LEASE_TAKEOVER')
  or to_state in ('SUCCEEDED','FAILED','CANCELLED','RECONCILIATION_REQUIRED','AWAITING_APPROVAL')"""


class RunInvalid(RuntimeError):
    pass


class Timeouts:
    """Completed and timed-out cases are counted apart; several timeouts in a row mean the run is measuring a fault, not the product."""
    def __init__(self, limit: int = MAX_TIMEOUTS_IN_A_ROW):
        self.limit, self.completed, self.timed_out, self.in_a_row = limit, 0, 0, 0

    def note(self, timed_out: bool) -> None:
        if not timed_out:
            self.completed += 1; self.in_a_row = 0; return
        self.timed_out += 1; self.in_a_row += 1
        if self.in_a_row >= self.limit: raise RunInvalid(f"{self.in_a_row} timeouts in a row ({self.completed} cases completed, {self.timed_out} timed out)")


def smoke_cases(cases: list[dict], n: int = 10) -> list[dict]:
    """A few cases that touch every pool (approval, worker kill), and within a pool different workflows and decisions."""
    pools: dict[tuple, dict[tuple, list]] = {}
    for c in cases:
        pools.setdefault((c.get("mode") == "approval", bool(c.get("kill_worker"))), {}).setdefault((c["workflow"], c.get("decision"), c.get("group")), []).append(c)
    queues = []
    for _, kinds in sorted(pools.items()):
        lanes, mixed = [list(v) for _, v in sorted(kinds.items(), key=str)], []
        while any(lanes):
            mixed += [lane.pop(0) for lane in lanes if lane]
        queues.append(mixed)
    picked: list[dict] = []
    while len(picked) < n and any(queues):
        for q in queues:
            if q and len(picked) < n: picked.append(q.pop(0))
    return picked


def submission_key(run_id: str, case_id: str, n: int) -> str:
    """Within the API's 128 characters whatever the run and case are called; the case stays readable."""
    return f"{run_id[-24:]}:{hashlib.sha256(f'{run_id}:{case_id}'.encode()).hexdigest()[:16]}:{case_id[-60:]}:{n}"


class StallDetector:
    def __init__(self, *, stall_s: float, total_s: float, start: float):
        self.stall_s, self.total_s, self.start, self.since, self.mark = stall_s, total_s, start, start, None

    def observe(self, now: float, *, waiting: int | None, mark: object) -> str | None:
        """waiting/mark are None when the database cannot be read; that is not progress."""
        if now - self.start >= self.total_s: return f"total limit of {self.total_s:.0f} s reached"
        if waiting == 0 or (mark is not None and mark != self.mark): self.since = now
        if mark is not None: self.mark = mark
        if now - self.since >= self.stall_s: return f"work waiting and nothing claimed or finished for {self.stall_s:.0f} s"
        return None


def stop_tree(p: subprocess.Popen) -> None:
    """Only the process this module started, with its children."""
    if os.name == "nt": subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
    else: p.kill()
    p.wait(30)


def supervise(cmd: list[str], poll, *, log: pathlib.Path, stall_s: float, total_s: float, interval: float = 15.0) -> dict:
    start = time.monotonic()
    watch, reason, last_line = StallDetector(stall_s=stall_s, total_s=total_s, start=start), "", start
    if (program := ROOT / cmd[0]).is_file(): cmd = [str(program), *cmd[1:]]     # Windows does not resolve a relative program path with cwd
    with open(log, "wb") as out:
        p = subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT, cwd=str(ROOT), env={**os.environ, "PYTHONUNBUFFERED": "1"})
        while p.poll() is None:
            time.sleep(interval)
            try: waiting, mark = poll()
            except Exception: waiting, mark = None, None
            now = time.monotonic()
            if now - last_line >= 60: print(f"t={now - start:.0f}s waiting={waiting} progress={mark}", flush=True); last_line = now
            if p.poll() is None and (reason := watch.observe(now, waiting=waiting, mark=mark) or ""):
                stop_tree(p); break
    if not reason and p.returncode != 0: reason = f"the harness ended with exit code {p.returncode}"
    return {"valid": not reason, "reason": reason, "seconds": round(time.monotonic() - start, 1), "exit_code": p.returncode}


# ------------------------------------------------------------------------------------------------ the local stack
def project() -> str: return os.environ.get("PILOT_PROJECT", "pilot_p1")


def sql(query: str) -> str:
    return subprocess.run(["docker", "exec", f"{project()}-postgres-1", "psql", "-U", "postgres", "-d", "pilot", "-At", "-v", "ON_ERROR_STOP=1", "-c", query],
                          capture_output=True, text=True, encoding="utf-8", check=True, timeout=30).stdout.strip()


def poll_stack() -> tuple[int, str]:
    return int(sql(WAITING)), sql(PROGRESS)


def unfinished() -> list[dict]:
    return json.loads(sql(f"select coalesce(json_agg(x),'[]') from (select id::text, tenant_id, workflow_id, state, business_key, cancel_requested, claim_count, "
                          f"lease_expires_at::text, created_at::text from executions where state not in {TERMINAL} order by created_at limit 500) x"))


def release() -> None:
    from run_oversight import Human
    people = {}
    for e in unfinished():
        t = e["tenant_id"]
        if t not in people: people[t] = Human(t, "oper")
        r = people[t].post(f"/v1/executions/{e['id']}/cancel")
        if r.status_code >= 300: print(f"could not cancel {e['id']} ({t}): {r.status_code}")


def diagnostics() -> dict:
    logs = subprocess.run(["docker", "logs", "--tail", "60", f"{project()}-worker-1"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    out = {"worker_log_tail": (logs.stdout + logs.stderr).splitlines()}
    try: out["unfinished"] = unfinished()
    except Exception as e: out["unfinished"] = f"database unreadable: {type(e).__name__}"
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="do", required=True)
    run = sub.add_parser("run"); run.add_argument("--name", required=True); run.add_argument("--expect", type=float, required=True)
    run.add_argument("--phase", default="phase6"); run.add_argument("cmd", nargs=argparse.REMAINDER)
    sub.add_parser("status"); sub.add_parser("release")
    a = ap.parse_args()
    if a.do == "status":
        for e in unfinished(): print(e["tenant_id"], e["state"], e["business_key"], e["id"])
        print(len(unfinished()), "unfinished"); return
    if a.do == "release":
        release(); time.sleep(20); print(len(unfinished()), "unfinished after release"); return
    import artifacts as A
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if left := unfinished():
        print(f"not started: {len(left)} unfinished executions (see `run_guard.py status`)"); raise SystemExit(4)
    record = A.Run.create(a.phase, f"guard-{a.name}", meta={"command": cmd, "expected_s": a.expect, "total_limit_s": 2 * a.expect, "stall_limit_s": STALL_S})
    print(f"guard {record.run_id}: expected {a.expect:.0f} s, stopped at {2 * a.expect:.0f} s or after {STALL_S} s without progress", flush=True)
    log = ROOT / ".data" / f"guard-{a.name}.log"
    result = supervise(cmd, poll_stack, log=log, stall_s=STALL_S, total_s=2 * a.expect)
    record.write_json("guard.json", result)
    record.write_json("diagnostics.json", diagnostics())
    record.write_bytes("output.log", log.read_bytes())
    record.finalize()
    print(f"{'VALID' if result['valid'] else 'INVALID: ' + result['reason']} after {result['seconds']} s; record {record.run_id}; log {log}")
    raise SystemExit(0 if result["valid"] else 3)


if __name__ == "__main__":
    main()
