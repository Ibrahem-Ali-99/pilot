"""Deterministic Phase 1 dataset generator. DEVELOPMENT corpus (implementer-controlled): NOT held-out. A future owner-controlled run can call
generate(seed=<owner seed>) with different seeds/ranges without touching implementation code."""
from __future__ import annotations

import json, pathlib, random

DS = pathlib.Path(__file__).resolve().parent / "datasets"
SYNTH_MAX = 260


def exp(portal, crm, ok, states, reg=None):
    return {"portal": portal, "crm_ref": crm, "expect_success": ok, "allowed_exec_states": states, **({"registration_id": reg} if reg else {})}


def case(cid, cat, scen, n, e, **kw):
    sid = n if isinstance(n, str) else f"SRC-{n:04d}"
    return {"case_id": cid, "category": cat, "scenario": scen, "customer_id": sid, "expected": e, **kw}


def stable(seed=1, n=100, start=1):
    return [case(f"stable-{i:03d}", "stable_deterministic", "register_new", start + i, exp("created", "equals_portal", True, ["SUCCEEDED"])) for i in range(n)]


def validation(start=101):
    cs, seed = [], {"portal_preexisting": [], "portal_conflicting": [], "crm_overrides": {}}
    n = start
    pre, conf = [], []
    for i in range(5): pre.append(f"SRC-{n:04d}"); n += 1
    for i in range(5): conf.append(f"SRC-{n:04d}"); n += 1
    bad = [("email", "not-an-email"), ("phone", "abc"), ("name", ""), ("category", "Unknown"), ("address", "")]
    inv = []
    for f, v in bad: sid = f"SRC-{n:04d}"; inv.append(sid); seed["crm_overrides"][sid] = {f: v}; n += 1
    seed["portal_preexisting"], seed["portal_conflicting"] = pre, conf
    for i, sid in enumerate(pre): cs.append(case(f"val-existing-match-{i}", "validation_conflicts", "existing_matching", sid, exp("preexisting", "equals_portal", True, ["SUCCEEDED"], reg=f"REG-{900000 + 1 + i}")))
    for i, sid in enumerate(conf): cs.append(case(f"val-existing-conflict-{i}", "validation_conflicts", "existing_conflicting", sid, exp("preexisting", "none", False, ["FAILED"], reg=f"REG-{900000 + 1 + len(pre) + i}")))
    for i, sid in enumerate(inv): cs.append(case(f"val-invalid-{bad[i][0]}", "validation_conflicts", f"invalid_{bad[i][0]}", sid, exp("absent", "none", False, ["FAILED"])))
    cs.append(case("val-pending-1", "validation_conflicts", "not_approved", 261, exp("absent", "none", False, ["FAILED"])))
    cs.append(case("val-pending-2", "validation_conflicts", "not_approved", 262, exp("absent", "none", False, ["FAILED"])))
    cs.append(case("val-absent-id", "validation_conflicts", "identifier_absent_in_crm", "SRC-9999", exp("absent", "none", False, ["FAILED"])))
    return cs, seed


def recovery(start=1):
    """Faults WITHOUT process termination (caught, classified failures and lost acknowledgements)."""
    cs, faults, n = [], [], start
    def add(scen, count, fl, e, cat="retry_recovery"):
        nonlocal n
        for i in range(count):
            sid = f"SRC-{n:04d}"; n += 1
            cs.append(case(f"{scen}-{i}", cat, scen, sid, e))
            for f in fl: faults.append({**f, "key": sid})
    add("portal_503_before_commit", 4, [dict(target="portal_register", fault="unavailable", remaining=1)], exp("created", "equals_portal", True, ["SUCCEEDED"]))
    add("crm_put_503_once", 3, [dict(target="crm_put", fault="unavailable", remaining=1)], exp("created", "equals_portal", True, ["SUCCEEDED"]))
    add("crm_put_lost_response", 3, [dict(target="crm_put", fault="lose_response", remaining=1)], exp("created", "equals_portal", True, ["SUCCEEDED"]))
    add("portal_lost_confirmation", 8, [dict(target="portal_register", fault="lose_confirmation", remaining=1)], exp("created", "equals_portal", True, ["SUCCEEDED"]), cat="uncertain_commit")
    add("portal_lost_confirmation_then_crm_503", 2, [dict(target="portal_register", fault="lose_confirmation", remaining=1), dict(target="crm_put", fault="unavailable", remaining=1)], exp("created", "equals_portal", True, ["SUCCEEDED"]), cat="uncertain_commit")
    add("crm_down_portal_registered", 3, [dict(target="crm_put", fault="unavailable", remaining=50)], exp("created", "none", False, ["FAILED"]))
    return cs, faults, n


def crashes(start=41):
    """Real worker process termination (os._exit(137) inside the worker, plus external container kills)."""
    cs, plan, n = [], {}, start
    def add(scen, count, point, cat="crash_recovery"):
        nonlocal n
        for i in range(count):
            sid = f"SRC-{n:04d}"; n += 1
            cs.append(case(f"{scen}-{i}", cat, scen, sid, exp("created", "equals_portal", True, ["SUCCEEDED"]), kill=point)); plan[sid] = point
    add("crash_before_submission", 4, "before:register")
    add("crash_after_possible_submission", 5, "after_click:register", cat="uncertain_commit")
    add("crash_after_register_step", 3, "after_step:register")
    add("crash_before_crm_update", 3, "before:update_crm")
    add("crash_after_crm_update", 3, "after_step:update_crm")
    return cs, plan, n


def write(name: str, cases: list[dict]) -> pathlib.Path:
    DS.mkdir(parents=True, exist_ok=True); p = DS / f"{name}.jsonl"
    p.write_text("".join(json.dumps(c) + "\n" for c in cases)); return p
