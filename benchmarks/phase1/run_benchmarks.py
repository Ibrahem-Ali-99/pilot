"""Phase 1 benchmark runner (host side). Usage: python benchmarks/phase1/run_benchmarks.py {correctness|recovery|crashes|concurrency|all}
Resource-safe: waits (and records) when host free RAM < FREE_RAM_FLOOR_GB. Raw results -> a new run directory under artifacts/phase2c/ (or PILOT_ARTIFACT_DIR)"""
from __future__ import annotations

import ctypes, json, os, pathlib, subprocess, sys, threading, time, uuid
import httpx

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import generate as G, harness as h
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1])); import guard

import artifacts
import resource_supervisor as rs
ROOT = h.ROOT; ART = pathlib.Path(os.environ["PILOT_ARTIFACT_DIR"]) if os.environ.get("PILOT_ARTIFACT_DIR") else artifacts.Run.create("phase2c", "phase1-bench").dir; ART.mkdir(parents=True, exist_ok=True)
FREE_RAM_FLOOR_GB = 2.0


def free_ram_gb() -> float:
    class MS(ctypes.Structure):
        _fields_ = [("l", ctypes.c_ulong), ("load", ctypes.c_ulong), ("tp", ctypes.c_ulonglong), ("ap", ctypes.c_ulonglong), ("tpf", ctypes.c_ulonglong), ("apf", ctypes.c_ulonglong), ("tv", ctypes.c_ulonglong), ("av", ctypes.c_ulonglong), ("ae", ctypes.c_ulonglong)]
    m = MS(); m.l = ctypes.sizeof(MS); ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)); return m.ap / 2**30


def ram_guard(log: list):
    t0 = time.time()
    while free_ram_gb() < FREE_RAM_FLOOR_GB:
        log.append({"t": time.time(), "event": "paused_low_ram", "free_gb": round(free_ram_gb(), 2)}); rs.pause(5)
        if time.time() - t0 > 600: raise RuntimeError("BLOCKED: host free RAM below floor for 10 minutes")


class Sampler(threading.Thread):
    """Samples host free RAM, container memory/CPU, chromium process count and DB connections."""
    def __init__(self, interval=3.0): super().__init__(daemon=True); self.stop = threading.Event(); self.rows = []; self.interval = interval
    def run(self):
        while not self.stop.is_set():
            row = {"t": time.time(), "host_free_gb": round(free_ram_gb(), 2)}
            r = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.Name}}|{{.MemUsage}}|{{.CPUPerc}}"], capture_output=True, text=True)
            row["containers"] = {l.split("|")[0]: l.split("|")[1:] for l in r.stdout.splitlines() if l.startswith("pilot_p1-")}
            top = subprocess.run(["docker", "top", "pilot_p1-worker-1"], capture_output=True, text=True)
            row["chromium_procs"] = sum(1 for l in top.stdout.splitlines() if "chrom" in l.lower() or "headless_shell" in l.lower())
            q = subprocess.run(["docker", "exec", "pilot_p1-postgres-1", "psql", "-U", "postgres", "-Atc", "select count(*) from pg_stat_activity where datname='pilot'"], capture_output=True, text=True)
            row["db_connections"] = int(q.stdout.strip() or 0) if q.stdout.strip().isdigit() else None
            self.rows.append(row); self.stop.wait(self.interval)


def evaluate(run_id: str, cases: list[dict], tenant: str = "ta") -> list[dict]:
    p = G.write(run_id, cases)
    (ART / "scoring").mkdir(parents=True, exist_ok=True); out = f"/out/{run_id}.jsonl"
    r = subprocess.run(h.COMPOSE + ["--profile", "tools", "run", "--rm", "-T", "evaluator", "--cases", f"/datasets/{p.name}", "--out", out, "--run-id", run_id, "--tenant", tenant], capture_output=True, text=True, env={**os.environ, "PILOT_SCORING_DIR": str((ART / "scoring").resolve()).replace("\\", "/")})
    if r.returncode: raise RuntimeError("evaluator failed: " + r.stderr[-500:])
    rows = [json.loads(l) for l in (ART / "scoring" / f"{run_id}.jsonl").read_text().splitlines()]
    return rows


def run_cases(run_id: str, cases: list[dict], window=4, tenant="ta", timeout=600, log=None) -> dict:
    ids, pending, t0 = {}, list(cases), time.time()
    live: dict[str, dict] = {}
    done: dict[str, dict] = {}
    with httpx.Client(headers={"Authorization": f"Bearer {h.KEY[tenant]}"}, timeout=30) as c:
        while (pending or live) and time.time() - t0 < timeout:
            while pending and len(live) < window:
                if log is not None: ram_guard(log)
                cs = pending.pop(0); r = h.submit(cs["customer_id"], f"{run_id}:{cs['case_id']}", tenant, client=c)
                if r["status"] != 202: done[cs["case_id"]] = {"state": f"API_{r['status']}", "detail": r}; continue
                live[cs["case_id"]] = {"id": r["id"], "t": time.time()}
            for k, v in list(live.items()):
                j = c.get(f"{h.API}/v1/executions/{v['id']}").json()
                if j.get("state") in h.TERMINAL: done[k] = {**j, "observed_s": round(time.time() - v["t"], 3)}; live.pop(k)
            rs.pause(0.4)
    for k, v in live.items(): done[k] = {"state": "TIMEOUT_NOT_TERMINAL", "id": v["id"]}
    return done


def merge(scores: list[dict], done: dict) -> list[dict]:
    out = []
    for s in scores:
        if "_global" in s: out.append(s); continue
        d = done.get(s["case_id"], {}); s["observed_s"] = d.get("observed_s"); out.append(s)
    return out


def write_jsonl(path: pathlib.Path, rows: list[dict], mode="w"):
    guard.check(path, appending_ok=(mode == "a"))
    with open(path, mode) as f:
        for r in rows: f.write(json.dumps(r, default=str) + "\n")


def set_worker(env: dict):
    rs.pause(0)                                                  # never restart a workload stopped for memory
    e = {**os.environ, **{k: str(v) for k, v in env.items()}}
    r = subprocess.run(h.COMPOSE + ["up", "-d", "--force-recreate", "--no-deps", "worker"], env=e, capture_output=True, text=True)
    t0 = time.time()
    while time.time() - t0 < 90:
        lg = subprocess.run(["docker", "logs", "--tail", "5", "pilot_p1-worker-1"], capture_output=True, text=True)
        if "worker_started" in lg.stdout + lg.stderr: return round(time.time() - t0, 2)
        rs.pause(0.5)
    raise RuntimeError("worker did not start")


def correctness(run_id=None):
    run_id = run_id or "corr" + uuid.uuid4().hex[:6]; log = []
    st = set_worker({}); s = Sampler(); s.start()
    vcases, seed = G.validation(101); cases = G.stable(n=100) + vcases
    h.reset(seed)
    t0 = time.time(); done = run_cases(run_id, cases, window=4, log=log, timeout=900); dur = time.time() - t0
    s.stop.set(); s.join()
    # API-level input rejections (never become executions)
    api_checks = []
    for name, body in (("missing_input", {}), ("bad_pattern", {"customer_id": "../etc"}), ("unknown_field", {"customer_id": "SRC-0001", "x": 1})):
        r = httpx.post(f"{h.API}/v1/executions", json={"workflow_id": "register_customer", "input": body, "idempotency_key": f"{run_id}:api-{name}"}, headers={"Authorization": f"Bearer {h.KEY['ta']}"})
        api_checks.append({"check": name, "status": r.status_code, "ok": r.status_code == 422})
    scores = merge(evaluate(run_id, cases), done)
    write_jsonl(ART / "correctness_results.jsonl", scores)
    write_jsonl(ART / "correctness_api_checks.jsonl", api_checks)
    guard.check(ART / "correctness_run_meta.json").write_text(json.dumps({"run_id": run_id, "duration_s": dur, "worker_startup_s": st, "pauses": log, "cases": len(cases), "worker_concurrency": 1}))
    write_jsonl(ART / "resource_samples_correctness.jsonl", s.rows)
    return scores


def recovery(run_id=None):
    run_id = run_id or "rec" + uuid.uuid4().hex[:6]; log = []
    set_worker({}); cases, faults, _ = G.recovery(1)
    h.reset({}, faults)
    done = run_cases(run_id, cases, window=3, log=log, timeout=900)
    scores = merge(evaluate(run_id, cases), done)
    write_jsonl(ART / "recovery_results.jsonl", scores)
    # phase 2: resubmit customers whose CRM was down: must NOT create another portal record
    down = [c for c in cases if c["scenario"] == "crm_down_portal_registered"]
    for c in down: httpx.post(f"{h.PORTAL_ADMIN}/admin/faults", json={"target": "crm_put", "key": c["customer_id"], "fault": "unavailable", "remaining": 0}, headers=h.ADM)
    again = [{**c, "case_id": c["case_id"] + "-resubmit", "scenario": "resubmit_after_crm_down", "expected": G.exp("created", "equals_portal", True, ["SUCCEEDED"])} for c in down]
    rid2 = run_id + "b"; done2 = run_cases(rid2, again, window=3, log=log)
    others = [{**c, "global_only": True} for c in cases if c["scenario"] != "crm_down_portal_registered"]
    sc2 = merge(evaluate(rid2, others + again), done2)
    write_jsonl(ART / "recovery_results.jsonl", sc2, mode="a")
    return scores + sc2


def crashes(run_id=None):
    run_id = run_id or "crash" + uuid.uuid4().hex[:6]; log = []
    cases, plan, _ = G.crashes(41)
    set_worker({"PILOT_ENABLE_TEST_HOOKS": "1", "PILOT_TEST_KILL_PLAN": json.dumps(plan), "PILOT_LEASE_SECONDS": "6", "PILOT_HEARTBEAT_SECONDS": "2"})
    h.reset({}, [])
    t0 = time.time(); done = run_cases(run_id, cases, window=1, log=log, timeout=1200); dur = time.time() - t0
    scores = merge(evaluate(run_id, cases), done)
    for s in scores:
        if "_global" not in s: s["claims"] = s.get("claim_count"); s["worker_crashed"] = (s.get("claim_count") or 0) >= 2
    write_jsonl(ART / "recovery_results.jsonl", scores, mode="a")
    guard.check(ART / "crash_run_meta.json").write_text(json.dumps({"run_id": run_id, "duration_s": dur, "lease_s": 6, "kill_plan_size": len(plan)}))
    set_worker({})
    return scores



def concurrency(run_id=None):
    """>= 10 scenarios. Controlled browser concurrency (1 Chromium per worker); the 2-worker scenario is gated on measured free RAM."""
    import concurrent.futures as cf
    run_id = run_id or "conc" + uuid.uuid4().hex[:6]; log = []; out = []; cases = []; n = 1
    set_worker({}); h.reset({})
    A = {"Authorization": f"Bearer {h.KEY['ta']}"}
    def sub(cid, key, tenant="ta"): return h.submit(cid, key, tenant)
    def scen(name, sid_n, fn):
        sid = f"SRC-{sid_n:04d}"; r = fn(sid); r.update(scenario=name, customer_id=sid); out.append(r); return r
    # S1-S3: same idempotency key x8 concurrently -> exactly one execution
    for i in range(3):
        def f(sid, i=i):
            key = f"{run_id}:dupkey-{i}"
            with cf.ThreadPoolExecutor(8) as ex: rs = list(ex.map(lambda _: sub(sid, key), range(8)))
            ids = {r["id"] for r in rs}; created = sum(1 for r in rs if r.get("created"))
            st = h.wait(list(ids)); 
            cases.append(G.case(f"dupkey-{i}", "concurrency", "same_idempotency_key_x8", sid, G.exp("created", "equals_portal", True, ["SUCCEEDED"]))); 
            return {"submissions": 8, "distinct_executions": len(ids), "created_true": created, "states": [v["state"] for v in st.values()], "expect": "1 execution, created once"}
        scen("same_idempotency_key_x8", n, f); n += 1
    # S4-S6: same logical object, 4 different keys concurrently -> serialized; exactly one portal commit
    for i in range(3):
        def f(sid, i=i):
            keys = [f"{run_id}:objkey-{i}-{j}" for j in range(4)]
            with cf.ThreadPoolExecutor(4) as ex: rs = list(ex.map(lambda k: sub(sid, k), keys))
            ids = [r["id"] for r in rs]; st = h.wait(ids)
            cases.append({**G.case(f"objkey-{i}-0", "concurrency", "same_object_4_keys", sid, G.exp("created", "equals_portal", True, ["SUCCEEDED"]))})
            # remaining keys are scored via the primary case's persisted-state check; record their states too
            return {"executions": 4, "states": sorted(v["state"] for v in st.values()), "expect": "all SUCCEEDED, exactly one committed portal row"}
        scen("same_object_4_different_keys", n, f); n += 1
    # S7-S8: conflicting idempotency key reuse -> 409
    for i in range(2):
        def f(sid, i=i):
            key = f"{run_id}:conflict-{i}"; a = sub(sid, key); b = sub(f"SRC-{n + 50 + i:04d}", key); h.wait([a["id"]])
            cases.append(G.case(f"conflict-{i}", "concurrency", "conflicting_idempotency_key", sid, G.exp("created", "equals_portal", True, ["SUCCEEDED"])))
            return {"first": a["status"], "second": b["status"], "expect": "202 then 409"}
        scen("conflicting_idempotency_key", n, f); n += 1
    # S9: cross-tenant same logical object at (nearly) the same time: per-tenant serialization only; portal uniqueness is the backstop
    def f(sid):
        a = sub(sid, f"{run_id}:xt-a", "ta"); b = sub(sid, f"{run_id}:xt-b", "tb"); sa = h.wait([a["id"]], "ta"); sb = h.wait([b["id"]], "tb")
        cases.append(G.case("xt-a", "concurrency", "cross_tenant_same_object", sid, G.exp("created", "equals_portal", True, ["SUCCEEDED"])))
        return {"tenant_a": [v["state"] for v in sa.values()], "tenant_b": [v["state"] for v in sb.values()], "expect": "observed only: serialization is per tenant; no duplicate portal rows possible"}
    scen("cross_tenant_same_object", n, f); n += 1
    # S10: two workers racing over 16 distinct customers
    t_wait = time.time()
    while free_ram_gb() < FREE_RAM_FLOOR_GB + 0.6 and time.time() - t_wait < 300: time.sleep(5)       # other projects fluctuate; wait up to 5 min, never loosen the gate
    free = free_ram_gb(); r = {"free_ram_before_gb": round(free, 2), "waited_s": round(time.time() - t_wait)}
    if free < FREE_RAM_FLOOR_GB + 0.6:
        r.update(status="BLOCKED_LOW_RAM", note=f"free RAM {free:.2f} GB < {FREE_RAM_FLOOR_GB}+0.6 GB needed for a second Chromium worker (measured worker footprint max 260 MiB); waited 300 s")
        out.append({**r, "scenario": "two_workers_16_customers"})
    else:
        e = {**os.environ}; subprocess.run(h.COMPOSE + ["up", "-d", "--no-deps", "--scale", "worker=2", "worker"], env=e, capture_output=True); time.sleep(12)
        samp = Sampler(); samp.start()
        batch = [G.case(f"race-{i:02d}", "concurrency", "two_workers_race", f"SRC-{100 + i:04d}", G.exp("created", "equals_portal", True, ["SUCCEEDED"])) for i in range(16)]
        done = run_cases(run_id, batch, window=16, log=log, timeout=300); samp.stop.set(); samp.join(); cases.extend(batch)
        ev = subprocess.run(["docker", "exec", "pilot_p1-postgres-1", "psql", "-U", "postgres", "-d", "pilot", "-Atc",
            f"select count(distinct worker_id), count(*) filter (where event_type='LEASE_TAKEOVER') from execution_events where execution_id in (select id from executions where idempotency_key like '{run_id}:race-%')"], capture_output=True, text=True).stdout.strip()
        peak = max((row["host_free_gb"] for row in samp.rows), default=None), min((row["host_free_gb"] for row in samp.rows), default=None)
        out.append({"scenario": "two_workers_16_customers", "states": dict(__import__("collections").Counter(v["state"] for v in done.values())), "distinct_workers_and_takeovers": ev, "min_free_ram_gb": peak[1], "chromium_procs_max": max((x["chromium_procs"] for x in samp.rows), default=None), "expect": "16 SUCCEEDED, each exactly one commit, 0 takeovers"})
        write_jsonl(ART / "resource_samples_two_workers.jsonl", samp.rows)
        subprocess.run(h.COMPOSE + ["up", "-d", "--no-deps", "--scale", "worker=1", "worker"], env=e, capture_output=True)
    scores = [s for s in evaluate(run_id, cases) if "_global" not in s]
    glob = [s for s in evaluate(run_id, cases) if "_global" in s]
    write_jsonl(ART / "concurrency_results.jsonl", [{"kind": "scenario", **o} for o in out] + [{"kind": "scored_case", **s} for s in scores] + glob)
    return out, scores




def external_kills(run_id=None, n_cases=6):
    """Harness-side SIGKILL of the worker container (docker kill) at seeded random delays after submission; the harness then restarts the container (Docker does not auto-restart after `docker kill`)."""
    import random
    run_id = run_id or "kill" + uuid.uuid4().hex[:6]; rnd = random.Random(7); log = []
    set_worker({"PILOT_LEASE_SECONDS": "6", "PILOT_HEARTBEAT_SECONDS": "2"}); h.reset({})
    cases = [G.case(f"extkill-{i}", "crash_recovery", "external_sigkill", 170 + i, G.exp("created", "equals_portal", True, ["SUCCEEDED"])) for i in range(n_cases)]
    rc0 = int(subprocess.run(["docker", "inspect", "-f", "{{.RestartCount}}", "pilot_p1-worker-1"], capture_output=True, text=True).stdout.strip() or 0)
    meta = []
    for c in cases:
        ram_guard(log)
        r = h.submit(c["customer_id"], f"{run_id}:{c['case_id']}"); d = rnd.uniform(0.6, 1.6); rs.pause(d)
        k = subprocess.run(["docker", "kill", "pilot_p1-worker-1"], capture_output=True, text=True)
        rs.pause(rnd.uniform(1.0, 3.0)); subprocess.run(["docker", "start", "pilot_p1-worker-1"], capture_output=True)      # harness acts as supervisor: docker kill is treated as manual stop by the restart policy
        done = h.wait([r["id"]], timeout=240); meta.append({"case": c["case_id"], "kill_after_s": round(d, 2), "kill_rc": k.returncode, "state": [v["state"] for v in done.values()]})
        t0 = time.time()
        while time.time() - t0 < 60 and subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", "pilot_p1-worker-1"], capture_output=True, text=True).stdout.strip() != "true": time.sleep(1)
    rc1 = int(subprocess.run(["docker", "inspect", "-f", "{{.RestartCount}}", "pilot_p1-worker-1"], capture_output=True, text=True).stdout.strip() or 0)
    scores = evaluate(run_id, cases)
    for s in scores:
        if "_global" not in s: s["worker_crashed"] = (s.get("claim_count") or 0) >= 2
    write_jsonl(ART / "recovery_results.jsonl", scores, mode="a")
    guard.check(ART / "external_kill_meta.json").write_text(json.dumps({"run_id": run_id, "restart_count_before": rc0, "restart_count_after": rc1, "kills": meta}, indent=1))
    set_worker({}); return scores, rc1 - rc0


def main(which: str) -> None:
    from collections import Counter
    from types import SimpleNamespace
    sup = rs.Supervisor(on_breach=rs.stop_pilot_worker)
    verdict = SimpleNamespace(write_json=lambda name, obj: (ART / name).write_text(json.dumps(obj, indent=1)))
    with rs.guarded(sup, verdict):
        if which in ("correctness", "all"): r = correctness(); print("correctness", sum(1 for x in r if x.get("classification") == "true_success"), "/", sum(1 for x in r if "_global" not in x))
        if which in ("recovery", "all"): recovery(); print("recovery done")
        if which in ("crashes", "all"): crashes(); print("crashes done")
        if which in ("concurrency", "all"):
            o, s = concurrency(); print(json.dumps(o, indent=1)[:3000]); print(Counter(x["classification"] for x in s))
        if which == "extkill":
            sc, rc = external_kills(); print("restarts", rc, Counter((x.get("classification"), x.get("claim_count")) for x in sc if "_global" not in x))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "all")
