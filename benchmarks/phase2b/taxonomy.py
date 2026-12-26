"""Failure taxonomy for the Phase 2 changed-interface cohort. Inputs: per-target diagnostic rows (oracle truth read AFTER resolution) for the Phase 2 system and for later systems.
Target-level class is assigned by the FIRST failing stage in pipeline order; workflow-level analysis reports the first blocking step, extra unresolved steps and what would have resolved it."""
import collections, json, pathlib, sys
ORDER = ["field:source_id", "field:name", "field:email", "field:phone", "field:company", "field:category", "field:address", "action:submit"]
def load(p): return [json.loads(l) for l in open(p, encoding="utf-8")]
def klass(r):
    if r["result"] == "correct": return None
    if r["result"] == "wrong": return "wrong_target_executed"
    fc = set(r["failed_checks"] or [])
    if not r["case_supported"]: return "intentionally_unresolvable"
    if not r["truth_present_in_page"]: return "candidate_extraction_failure"
    if r["t2_rank"] is None: return "candidate_retrieval_failure"
    if not r["t2_top_correct"]: return "deterministic_ranking_failure"
    if r["model_called"] and r["model_cid_truth"] not in (None, r["target"]): return "incorrect_model_proposal"
    if r["model_called"] and r["model_cid_truth"] == r["target"]: return "correct_model_proposal_rejected_by_validator"
    if fc & {"candidate_live", "fingerprint_unchanged", "page_unchanged", "form_unchanged", "candidate_in_observation"}: return "stale_observation"
    if fc & {"section_matches", "one_to_one", "not_claimed_by_sibling_target"}: return "incorrect_form_or_section_association"
    if "no_equivalent_competitor" in fc or (r["t2_margin"] is not None and not r["t2_accepted"] and "margin" in (r["reason"] or "")): return "ambiguous_control"
    return "legitimate_semantic_equivalent_rejected"       # truth ranked first but evidence rules / thresholds (lexical, distinctive, semantic) refused it
def main(base, improved: dict):
    B = load(base); S = [r for r in B if r["case_supported"]]; tc = collections.Counter(klass(r) for r in S if klass(r)); by = collections.defaultdict(list)
    for r in S: by[r["case"]].append(r)
    imp = {k: {(r["case"], r["target"]): r for r in load(v)} for k, v in improved.items()}
    wf = []; blocks = collections.Counter(); extra = collections.Counter(); fixable = collections.Counter(); n_fail = 0
    for c, rs in sorted(by.items()):
        rs = sorted(rs, key=lambda r: ORDER.index(r["target"])); fails = [r for r in rs if r["result"] != "correct"]
        if not fails: continue
        n_fail += 1; first = fails[0]; blocks[first["target"]] += 1; extra[len(fails) - 1] += 1
        resolved_by = [k for k, d in imp.items() if all(d[(c, r["target"])]["result"] == "correct" for r in rs if (c, r["target"]) in d) and all((c, r["target"]) in d for r in rs)]
        fx = resolved_by[0] if resolved_by else "unresolved_by_any_improved_system"; fixable[fx] += 1
        wf.append({"case": c, "category": rs[0]["category"], "first_blocking_step": first["target"], "first_class": klass(first), "n_unresolved_steps": len(fails), "classes": sorted({klass(r) for r in fails}), "resolved_by_first_system": fx,
                   "evidence_missing": sorted({(r["reason"] or "")[:60] for r in fails})[:3]})
    cat = collections.Counter((r["category"], klass(r)) for r in S if klass(r))
    out = {"system": "Phase 2 deterministic scorer + validator (no model), development e2e cohort", "supported_workflows": len(by), "workflows_with_any_failure": n_fail, "supported_targets": len(S), "target_failures": sum(tc.values()), "target_failure_classes": dict(tc.most_common()),
           "workflow_first_blocking_step": dict(blocks.most_common()), "workflow_extra_unresolved_steps_hist": dict(sorted(extra.items())), "workflow_resolvable_by": dict(fixable.most_common()), "per_category_target_failures": {f"{a}|{b}": n for (a, b), n in sorted(cat.items())}, "workflows": wf,
           "classes_not_observable_at_this_level": ["browser_execution_error", "application_validation_failure", "runtime_verification_failure", "coordinator_or_infrastructure_failure (see full-stack rows)"]}
    return out
if __name__ == "__main__":
    base = sys.argv[1]; improved = dict(a.split("=", 1) for a in sys.argv[3:]); out = main(base, improved); pathlib.Path(sys.argv[2]).write_text(json.dumps(out, indent=1)); print(json.dumps({k: v for k, v in out.items() if k != "workflows"}, indent=1))
