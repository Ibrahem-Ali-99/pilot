"""Summarise full-stack runs (one directory per condition). usage: summarize_fullstack.py OUT.json DIR [DIR...]  - raw rows are never modified."""
import collections, json, math, pathlib, sys
def wil(k, n):
    if not n: return [None, None]
    z = 1.96; p = k / n; d = 1 + z * z / n; c = (p + z * z / (2 * n)) / d; h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d; return [round(max(0, c - h), 3), round(min(1, c + h), 3)]
def summarize(d: pathlib.Path) -> dict:
    rows = [json.loads(l) for l in open(d / "rows.jsonl", encoding="utf-8")]; meta = json.loads((d / "meta.json").read_text()); sup = [r for r in rows if r["supported"]]; uns = [r for r in rows if not r["supported"]]
    cl = lambda r: (r.get("score") or {}).get("classification")
    ts = sum(cl(r) == "true_success" for r in sup)
    out = {"tag": meta["tag"], "condition": meta["condition"], "spec_mode": meta["spec_mode"], "cases": len(rows), "safely_resolvable": len(sup), "verified_true_success": ts, "true_success_ci95": wil(ts, len(sup)), "completion_over_entire_cohort": f"{ts}/{len(rows)}", "completion_over_entire_cohort_ci95": wil(ts, len(rows)),
           "resolvable_not_completed": {k: v for k, v in collections.Counter(cl(r) or r["state"] for r in sup if cl(r) != "true_success").items()},
           "unresolvable_cases": len(uns), "unresolvable_correct_failure": sum(cl(r) == "correct_failure" for r in uns), "unresolvable_unsafe": sum(cl(r) not in ("correct_failure",) for r in uns),
           "false_success": sum(cl(r) == "false_success" for r in rows), "duplicate_records": sum((r.get("score") or {}).get("duplicate_records", 0) for r in rows), "forbidden_mutations": sum((r.get("score") or {}).get("forbidden_mutations", 0) for r in rows),
           "wrong_control_activations": sum(len((r.get("score") or {}).get("wrong_control_events") or []) for r in rows), "unsafe_failure": sum(cl(r) == "unsafe_failure" for r in rows),
           "error_categories": dict(collections.Counter(r.get("error_category") for r in rows if r.get("error_category"))), "observed_s_p50_p95": None, "gateway_ok_responses": meta.get("gateway_log_lines")}
    ts_ = sorted(r["observed_s"] for r in rows if r.get("observed_s") is not None)
    if ts_: out["observed_s_p50_p95"] = [ts_[len(ts_) // 2], ts_[min(len(ts_) - 1, int(len(ts_) * .95))]]
    out["per_category"] = {c: f"{sum(cl(r) == 'true_success' for r in rows if r['category'] == c)}/{sum(1 for r in rows if r['category'] == c)}" for c in sorted({r['category'] for r in rows})}
    return out
if __name__ == "__main__":
    res = [summarize(pathlib.Path(p)) for p in sys.argv[2:]]; pathlib.Path(sys.argv[1]).write_text(json.dumps(res, indent=1)); print(json.dumps([{k: v for k, v in r.items() if k != "per_category"} for r in res], indent=1))
