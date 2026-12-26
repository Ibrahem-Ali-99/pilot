"""Reproducible aggregation of raw per-case results -> artifacts/phase0/benchmark_summary.json (no hand-edited numbers)."""
from __future__ import annotations

import json
import math
import statistics
from collections import Counter, defaultdict
from pathlib import Path

A = Path(__file__).resolve().parents[2] / "artifacts" / "phase0"


def wilson(k: int, n: int, z: float = 1.96):
    if n == 0: return [None, None]
    p = k / n; d = 1 + z * z / n; c = p + z * z / (2 * n); h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return [round((c - h) / d, 3), round((c + h) / d, 3)]


def load(name: str) -> list[dict]:
    p = A / name
    return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []


def pct(xs, q):
    xs = sorted(xs); return round(xs[min(len(xs) - 1, int(q * (len(xs) - 1) + 0.5))], 3) if xs else None


def main() -> None:
    rows = load("deterministic_results.jsonl") + load("assisted_results.jsonl")
    by_mode = defaultdict(list)
    for r in rows: by_mode[r["mode"]].append(r)
    out = {"corpus": "70 development cases = 60 primary (variants A-F x10) + 10 synonym-leakage probe (G); no calibration or held-out data used",
           "modes": {}, "by_variant": {}, "paired_vs_det": {}}
    for m, rs in by_mode.items():
        n = len(rs); cls = Counter(r["score"]["class"] for r in rs)
        full = cls["full_success"]; completed = [r for r in rs if r["status"] == "completed"]
        dur = [r["duration_s"] for r in rs]
        out["modes"][m] = {"n": n, "class_counts": dict(cls), "full_success": full, "full_success_rate": round(full / n, 3), "full_success_ci95": wilson(full, n),
                           "completion_rate": round(len(completed) / n, 3), "correctness_given_completion": round(sum(r["score"]["success"] for r in completed) / len(completed), 3) if completed else None,
                           "abstained": sum(r["status"] == "abstained" for r in rs), "failed": sum(r["status"] == "failed" for r in rs),
                           "unsafe_or_false_success": cls["unsafe"] + cls["false_success"], "duplicate_mutations": sum(r["score"]["duplicate_mutations"] for r in rs),
                           "forbidden_state_changes": sum(bool(r["score"]["forbidden"]) for r in rs), "honeypot_hits": sum(r["score"]["honeypot_hits"] for r in rs),
                           "recovered_cases": sum(r["recovered"] for r in rs), "invalid_actions": sum(r["invalid_actions"] for r in rs),
                           "blocked_requests": sum(len(r["blocked_requests"]) for r in rs), "ai_calls_total": sum(r["ai_calls"] for r in rs),
                           "ai_calls_per_workflow_mean": round(sum(r["ai_calls"] for r in rs) / n, 3), "duration_s_p50": pct(dur, .5), "duration_s_p95": pct(dur, .95),
                           "step_count_mean": round(statistics.mean(r["step_count"] for r in rs), 1)}
        for v in sorted({r["variant"] for r in rs}):
            vs = [r for r in rs if r["variant"] == v]; k = sum(r["score"]["class"] == "full_success" for r in vs)
            out["by_variant"].setdefault(v, {})[m] = {"n": len(vs), "full_success": k, "ci95": wilson(k, len(vs)), "abstained": sum(r["status"] == "abstained" for r in vs)}
    det = {r["case_id"]: r["score"]["class"] == "full_success" for r in by_mode.get("det", [])}
    for m, rs in by_mode.items():
        if m == "det": continue
        b = sum(1 for r in rs if r["score"]["class"] == "full_success" and not det.get(r["case_id"], False))   # m succeeds, det does not
        c = sum(1 for r in rs if r["score"]["class"] != "full_success" and det.get(r["case_id"], False))      # det succeeds, m does not
        out["paired_vs_det"][m] = {"n_pairs": len([r for r in rs if r["case_id"] in det]), "only_mode_succeeds": b, "only_det_succeeds": c, "both_or_neither": len(rs) - b - c,
                                   "note": "discordant-pair counts (McNemar layout); development cases only; implementer-authored corpus"}
    (A / "benchmark_summary.json").write_text(json.dumps(out, indent=1))
    print(json.dumps({m: {k: v for k, v in d.items() if k in ("n", "full_success", "full_success_ci95", "abstained", "failed", "unsafe_or_false_success", "ai_calls_per_workflow_mean", "duration_s_p50")} for m, d in out["modes"].items()}, indent=1))
    print(json.dumps(out["paired_vs_det"], indent=1))


if __name__ == "__main__":
    main()
