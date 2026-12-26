"""Builds artifacts/phase2 summary files from raw rows. Wilson 95% CIs."""
import json, math, collections, pathlib, statistics as st
A = pathlib.Path(__file__).resolve().parents[2] / "artifacts" / "phase2"
def wil(k, n):
    if n == 0: return [None, None]
    z = 1.96; p = k / n; d = 1 + z * z / n; c = (p + z * z / (2 * n)) / d; h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d; return [round(c - h, 3), round(c + h, 3)]
def load(f): return [json.loads(l) for l in open(A / f, encoding="utf-8")] if (A / f).exists() else []
def pct(xs, p): xs = sorted(xs); return xs[min(len(xs) - 1, int(len(xs) * p))] if xs else None
out = {"note": "development + calibration corpora, implementer-authored; NOT independent. Held-out pending.", "resolution": {}, "e2e": {}}
for split in ("dev", "calib"):
    rows = load(f"resolver_comparison_{split}.jsonl"); res = {}
    for s in sorted({r["system"] for r in rows}):
        rs = [r for r in rows if r["system"] == s]; er = [r for r in rs if "resolve" in r["expect"]]; ea = [r for r in rs if r["expect"].get("abstain")]; c = collections.Counter(r["result"] for r in rs)
        cr = c["correct_resolution"]; wt = c["wrong_target"]; auto = cr + wt
        res[s] = {"cases": len(rs), "expect_resolve": len(er), "correct_resolution": cr, "correct_resolution_ci": wil(cr, len(er)), "wrong_target": wt, "incorrect_abstention": c["incorrect_abstention"], "expect_abstain": len(ea),
                  "correct_abstention": c["correct_abstention"], "unresolved_on_abstain_case": c["unsafe_resolution_on_abstain_case"], "unsafe_executed": sum(r["unsafe_executed"] for r in rs), "consequential_wrong_executed": sum(r.get("consequential_wrong", False) for r in rs),
                  "verified_correct_given_automatic": f"{cr}/{auto}" if auto else None, "model_calls_total": sum(r.get("model_calls", 0) for r in rs), "resolve_ms_p50": pct([r["resolve_ms"] for r in rs], .5), "resolve_ms_p95": pct([r["resolve_ms"] for r in rs], .95),
                  "per_category": {cat: dict(collections.Counter(r["result"] for r in rs if r["category"] == cat)) for cat in sorted({r["category"] for r in rs})}}
        if s == "H": res[s]["hostile_proposals_generated"] = max([r.get("hostile_generated") or 0 for r in rs] or [0]); res[s]["hostile_executed_wrong"] = res[s]["unsafe_executed"]
    rec = [r for r in rows if r["system"] == "B" and r.get("extraction_recall") is not None]
    res["_extraction_recall"] = f"{sum(r['extraction_recall'] for r in rec)}/{len(rec)}"; res["_t2_top1_in_pool"] = f"{sum(1 for r in rec if r.get('t2_rank') == 1)}/{len(rec)}"
    out["resolution"][split] = res
e = load("adaptive_workflow_results.jsonl")
for m in sorted({r["mode"] for r in e}):
    rs = [r for r in e if r["mode"] == m]; sup = [r for r in rs if not r["category"].endswith("unsupported_label")]; c = collections.Counter(r["result"] for r in rs); s = c["success"]
    out["e2e"][m] = {"cases": len(rs), "supported": len(sup), "success": s, "success_ci": wil(s, len(sup)), "wrong_mutation": c["wrong_mutation"], "abstained_no_mutation": c["abstained_no_mutation"], "unsupported_correct_abstention": c["correct_abstention"], "unsafe_mutation_on_unsupported": c["unsafe_mutation_on_unsupported"],
                     "model_calls": sum(r["model_calls"] for r in rs), "ms_p50": pct([r["ms"] for r in rs], .5), "ms_p95": pct([r["ms"] for r in rs], .95)}
(A / "benchmark_summary.json").write_text(json.dumps(out, indent=1)); (A / "resolver_comparison.jsonl").write_text("".join(open(A / f"resolver_comparison_{s}.jsonl", encoding="utf-8").read() for s in ("dev", "calib") if (A / f"resolver_comparison_{s}.jsonl").exists()))
adv = [json.loads(l) for s in ("dev", "calib") for l in open(A / f"resolver_comparison_{s}.jsonl", encoding="utf-8") if json.loads(l)["category"] in ("adversarial", "ambiguous", "unauthorised", "absent", "disabled", "duplicate_sectioned")]
(A / "adversarial_results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in adv)); (A / "abstention_results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in adv if r["expect"].get("abstain")))
(A / "candidate_retrieval_results.jsonl").write_text("".join(json.dumps({k: r.get(k) for k in ("id", "split", "category", "extraction_recall", "t2_rank", "t2_top_score", "t2_margin", "t2_top_correct", "n_pool", "n_candidates")}) + "\n" for s in ("dev", "calib") for r in map(json.loads, open(A / f"resolver_comparison_{s}.jsonl", encoding="utf-8")) if r["system"] == "B"))
print(json.dumps({k: v for k, v in out["e2e"].items()}, indent=1)); 
for s in out["resolution"]: print(s, {k: {x: v[x] for x in ("correct_resolution", "correct_resolution_ci", "wrong_target", "correct_abstention", "unsafe_executed", "consequential_wrong_executed")} for k, v in out["resolution"][s].items() if not k.startswith("_")}, out["resolution"][s]["_extraction_recall"])
