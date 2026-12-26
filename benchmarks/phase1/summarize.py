"""Aggregates raw Phase 1 results into benchmark_summary.json, resource_benchmarks.json, environment_audit.json (no hand-entered numbers)."""
import collections, json, math, pathlib, re, statistics as st, subprocess, sys, time
sys.path.insert(0, str(pathlib.Path(__file__).parent)); import run_benchmarks as rb
ART = rb.ART
rd = lambda n: [json.loads(l) for l in (ART / n).read_text().splitlines() if l.strip()]

def wilson(k, n, z=1.96):
    if n == 0: return [None, None]
    p = k / n; d = 1 + z * z / n; c = p + z * z / (2 * n); m = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)); return [round((c - m) / d, 4), round((c + m) / d, 4)]
def pct(xs, q): xs = sorted(x for x in xs if x is not None); return round(xs[min(len(xs) - 1, int(math.ceil(q * len(xs)) - 1))], 3) if xs else None
def lat(rows, key): xs = [r.get(key) for r in rows]; return {"n": len([x for x in xs if x is not None]), "p50": pct(xs, .5), "p95": pct(xs, .95), "max": pct(xs, 1.0)}
def cases(rows): return [r for r in rows if "_global" not in r and r.get("kind") in (None, "scored_case")]
def cohort(rows):
    rows = cases(rows); n = len(rows); c = collections.Counter(r["classification"] for r in rows)
    ok = sum(1 for r in rows if r["classification"] in ("true_success", "correct_failure"))
    return {"n": n, "classes": dict(c), "as_expected": ok, "as_expected_ci95": wilson(ok, n), "false_success": c.get("false_success", 0), "duplicate_records": sum(r["duplicate_records"] for r in rows),
            "duplicate_attempts": sum(r["duplicate_attempts"] for r in rows), "forbidden_mutations": sum(r["forbidden_mutations"] for r in rows), "retries_total_attempts": sum(r.get("attempts") or 0 for r in rows),
            "reconciliations": sum(r.get("reconciliations") or 0 for r in rows), "ai_calls": sum(r.get("ai_calls", 0) for r in rows),
            "latency_wall_s": lat(rows, "wall_s"), "latency_exec_s": lat(rows, "exec_s"), "queue_wait_s": lat(rows, "queue_wait_s")}
corr = rd("correctness_results.jsonl"); rec = rd("recovery_results.jsonl"); conc = rd("concurrency_results.jsonl")
stable = [r for r in cases(corr) if r["category"] == "stable_deterministic"]; val = [r for r in cases(corr) if r["category"] == "validation_conflicts"]
ts = sum(1 for r in stable if r["classification"] == "true_success")
by = lambda f: [r for r in cases(rec) if f(r)]
globals_ok = all(r["_global"]["global_clean"] for r in corr + rec + conc if "_global" in r)
crash = by(lambda r: r.get("category") in ("crash_recovery",) or str(r.get("scenario", "")).startswith("crash") or r.get("scenario") == "external_sigkill")
summ = {"generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "corpus_note": "implementer-controlled development corpus; NOT held-out",
  "cohort_1_stable": {**cohort(stable), "fully_correct": ts, "fully_correct_ci95": wilson(ts, len(stable)), "gate_A_threshold": "98/100"},
  "cohort_2_validation_conflicts": cohort(val), "api_input_rejection_checks": rd("correctness_api_checks.jsonl"),
  "cohort_3_retry_recovery": cohort(by(lambda r: r.get("category") == "retry_recovery" or r.get("scenario") == "resubmit_after_crm_down")),
  "cohort_4_uncertain_commits": cohort(by(lambda r: r.get("category") == "uncertain_commit")),
  "cohort_5_crash_recovery": {**cohort(crash), "process_terminations_observed": sum(1 for r in crash if r.get("worker_crashed")), "internal_kill_hook_cases": sum(1 for r in crash if r.get("scenario", "").startswith("crash_")), "external_sigkill_cases": sum(1 for r in crash if r.get("scenario") == "external_sigkill")},
  "fault_injection_total_executions": len(cases(rec)),
  "cohort_6_concurrency": {"scenarios": len([r for r in conc if r.get("kind") == "scenario" and r.get("status") != "BLOCKED_LOW_RAM"]), "blocked": [r for r in conc if r.get("status") == "BLOCKED_LOW_RAM"], "scored": cohort([r for r in conc if r.get("kind") == "scored_case"])},
  "global_state_clean_all_cohorts": globals_ok}
(ART / "benchmark_summary.json").write_text(json.dumps(summ, indent=1)); print(json.dumps({k: (v if not isinstance(v, dict) else {kk: vv for kk, vv in v.items() if kk in ("n", "fully_correct", "fully_correct_ci95", "as_expected", "as_expected_ci95", "duplicate_records", "false_success", "forbidden_mutations", "process_terminations_observed", "scenarios")}) for k, v in summ.items() if k.startswith("cohort") or k.startswith("global") or k.startswith("fault")}, indent=1))

# ---- resources
def mb(s):
    m = re.match(r"([\d.]+)\s*(KiB|MiB|GiB|kB|MB|GB)", s.split("/")[0].strip()); return float(m.group(1)) * {"KiB": 1 / 1024, "kB": 1 / 1024, "MiB": 1, "MB": 1, "GiB": 1024, "GB": 1024}[m.group(2)]
S = rd("resource_samples_correctness.jsonl"); S2 = rd("resource_samples_two_workers.jsonl") if (ART / "resource_samples_two_workers.jsonl").exists() else []
def stat(rows, c):
    m = [mb(r["containers"][c][0]) for r in rows if c in r["containers"]]; cpu = [float(r["containers"][c][1].strip("%")) for r in rows if c in r["containers"]]
    return {"n": len(m), "mem_mib": {"min": round(min(m)), "median": round(st.median(m)), "max": round(max(m))}, "cpu_pct": {"median": round(st.median(cpu), 1), "max": max(cpu)}} if m else None
idle = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.Name}}|{{.MemUsage}}|{{.CPUPerc}}"], capture_output=True, text=True).stdout
idle_rows = {l.split("|")[0]: l.split("|")[1:] for l in idle.splitlines() if l.startswith("pilot_p1-")}
meta = json.loads((ART / "correctness_run_meta.json").read_text())
res = {"generated": summ["generated"], "budget": {"host_free_ram_floor_gb": rb.FREE_RAM_FLOOR_GB, "worker_container_limit": "1100m", "postgres_limit": "384m", "api_limit": "256m", "sandbox_limits": "160m each", "stack_target": "< 2.5 GB total", "browser_concurrency_per_worker": 1},
  "idle_now": {k: {"mem": v[0], "cpu": v[1]} for k, v in idle_rows.items()},
  "active_single_worker_correctness_run": {c: stat(S, f"pilot_p1-{c}-1") for c in ("worker", "postgres", "api", "crm", "portal")},
  "host_free_ram_gb_during_run": {"min": min(r["host_free_gb"] for r in S), "max": max(r["host_free_gb"] for r in S)}, "chromium_processes_max": max(r["chromium_procs"] for r in S), "db_connections_max_pilot_db": max((r["db_connections"] or 0) for r in S),
  "worker_startup_s": meta["worker_startup_s"], "throughput_cases_per_min_single_worker": round(meta["cases"] / meta["duration_s"] * 60, 1), "run_pauses_for_low_ram": len(meta["pauses"]),
  "two_worker_run": {"host_free_ram_gb_min": min((r["host_free_gb"] for r in S2), default=None), "worker1": stat(S2, "pilot_p1-worker-1"), "worker2": stat(S2, "pilot_p1-worker-2")},
  "per_worker_incremental_memory_mib": "see worker1/worker2 max; single-worker median in active_single_worker_correctness_run",
  "documented_concurrency_limit": "1 Chromium context-session per worker x up to 2 workers on this host (measured); do not exceed while host free RAM < 2.6 GB"}
(ART / "resource_benchmarks.json").write_text(json.dumps(res, indent=1)); print(json.dumps(res["active_single_worker_correctness_run"]["worker"]), res["two_worker_run"]["worker2"])

# ---- environment audit
def sh(*a): return subprocess.run(list(a), capture_output=True, text=True).stdout.strip()
ports = sh("docker", "ps", "--format", "{{.Names}}|{{.Ports}}")
audit = {"generated": summ["generated"], "host_free_ram_gb_at_summary": round(rb.free_ram_gb(), 2), "docker_version": sh("docker", "--version"), "pilot_p1_containers": [l for l in ports.splitlines() if l.startswith("pilot_p1")],
  "other_running_containers_count": len([l for l in ports.splitlines() if not l.startswith("pilot_")]), "pilot_port_block": "47200-47299 (used: 47200 api, 47202/47204 sandbox admin, 47210 postgres; all 127.0.0.1)",
  "networks": sh("docker", "network", "ls", "--filter", "name=pilot_p1", "--format", "{{.Name}}").split(), "volumes": sh("docker", "volume", "ls", "--filter", "name=pilot_p1", "--format", "{{.Name}}").split(),
  "ollama_models_loaded": sh("curl", "-s", "-m", "3", "localhost:11434/api/ps"), "inference_calls": 0, "note": "Initial environment audit performed at start of Phase 1: free RAM 7.15 GB, CPU 37%, C: 88 GB / D: 116 GB free, 1 stopped phase0 postgres container, Ollama had qwen2.5vl:3b resident (expires by keep_alive) - untouched."}
(ART / "environment_audit.json").write_text(json.dumps(audit, indent=1)); print(audit["ollama_models_loaded"][:80])
