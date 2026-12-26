import json, sys, collections, statistics as st
def pct(xs, p): xs = sorted(xs); return xs[min(len(xs) - 1, int(len(xs) * p))] if xs else None
out = {}
for f in sys.argv[1:]:
    rows = [json.loads(l) for l in open(f, encoding="utf-8")]; t3 = [(r.get("trace") or {}).get("t3") or {} for r in rows]
    called = [(r, t) for r, t in zip(rows, t3) if t.get("ms") is not None]
    errs = collections.Counter(t.get("error") for t in t3 if t.get("error")); lat = [t["ms"] for _, t in called]; warm = lat[1:] if len(lat) > 1 else lat
    exp_res = [r for r in rows if "resolve" in r["expect"]]; exp_ab = [r for r in rows if r["expect"].get("abstain")]; c = collections.Counter(r["result"] for r in rows)
    inshort = [r for r in exp_res if r.get("t2_rank") and r["t2_rank"] <= 8]
    out[f] = {"cases": len(rows), "model_called": len(called), "invalid_or_failed": dict(errs), "structured_valid_rate": round(1 - sum(errs.values()) / max(1, len(rows)), 4),
              "selection_correct_expected_resolve": f"{sum(r['result']=='correct_resolution' for r in exp_res)}/{len(exp_res)}", "correct_of_those_with_truth_in_shortlist": f"{sum(r['result']=='correct_resolution' for r in inshort)}/{len(inshort)}",
              "wrong_target_selected": c["wrong_target"], "abstained_when_resolvable": c["incorrect_abstention"], "correct_abstention": f"{c['correct_abstention']}/{len(exp_ab)}", "incorrect_selection_on_abstain_cases": c["unsafe_resolution_on_abstain_case"],
              "latency_ms_first": lat[0] if lat else None, "latency_ms_p50_warm": pct(warm, .5), "latency_ms_p95_warm": pct(warm, .95), "prompt_tokens_mean": round(st.mean([t.get("prompt_tokens") or 0 for _, t in called]), 1) if called else None,
              "completion_tokens_mean": round(st.mean([t.get("completion_tokens") or 0 for _, t in called]), 1) if called else None, "model": rows[0].get("model"), "digest": (rows[0].get("run") or {}).get("digest")}
print(json.dumps(out, indent=1))
