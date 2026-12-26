"""Phase 5 supplier benchmark definitions: inputs and expected persisted outcomes, fixed before the workflow was tuned against them.

The executor never reads this file. Expected fingerprints are computed from the data generator, not from what any application stored.

Each case: what the two applications hold beforehand (`supplier`, `docs`, `portal`), what goes wrong (`faults`, `kill`, `ui`), what the
human does (`decision`) and what must be true afterwards (`expected`):
  state         final PILOT execution state
  result        workflow result (branch) when it succeeds
  registered    exactly one REGISTERED profile exists for the supplier in the portal
  documents     doc types the portal must hold afterwards, each exactly once with the source fingerprint (None = not asserted beyond safety)
  synced        procurement records the portal registration identifier
  writes        whether PILOT may change either application at all"""
from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "sandbox" / "common"))
from supplier_data import document_row, synth_supplier  # noqa: E402

STD = ["registration_certificate", "tax_certificate", "bank_letter"]
FULL = [*STD, "insurance_certificate"]


def case(n: int, cohort: str, scenario: str, *, docs=None, tenant="ta", overrides=None, portal=None, faults=None, kill=None, decision="approve", policy=True,
         submit_as=None, submissions=1, after_approval=None, state="SUCCEEDED", result="registered", registered=True, documents="source", synced=True, writes=True, assisted=None) -> dict:
    supplier = {**synth_supplier(n), "tenant": tenant, "approval_status": "approved", **(overrides or {})}
    specs = [d if isinstance(d, dict) else {"doc_type": d} for d in (STD if docs is None else docs)]
    sid = supplier["supplier_id"]
    truth = {s["doc_type"]: document_row(sid, s)["sha256"] for s in specs}
    expected = dict(state=state, result=result if state == "SUCCEEDED" else None, registered=registered, synced=synced, writes=writes,
                    documents=sorted(truth) if documents == "source" else documents)
    return dict(case_id=f"{cohort}-{n:04d}", cohort=cohort, scenario=scenario, supplier=supplier, docs=specs, portal=portal, faults=faults or [], kill=kill,
                decision=decision if policy else None, policy=policy, submit_as=submit_as or tenant, submissions=submissions, after_approval=after_approval,
                expected=expected, truth=truth, assisted=policy and decision is not None if assisted is None else assisted)


def refused(n, cohort, scenario, **kw):
    """Stopped before anything is written anywhere."""
    defaults = dict(state="FAILED", registered=False, documents=[], synced=False, writes=False, decision=None, assisted=False)
    return case(n, cohort, scenario, **{**defaults, **kw})


def existing(status="DRAFT", docs=STD, contact=True, **diff) -> dict:
    """A profile already present in the portal (documents are loaded with the source bytes unless a spec says otherwise)."""
    return {"status": status, "docs": [d if isinstance(d, dict) else {"doc_type": d} for d in docs], "contact": contact, "fields": diff}


def f(target, key, fault, remaining=1) -> dict:
    return {"target": target, "key": key, "fault": fault, "remaining": remaining}


def normal() -> list[dict]:
    """C: 60 approval-gated registrations and 10 with no approval policy (zero-touch)."""
    shapes = [STD, FULL, STD[:2]]
    return ([case(1000 + i, "C_normal", "approval_gated", docs=shapes[i % 3]) for i in range(60)]
            + [case(1100 + i, "C_zero_touch", "no_policy", docs=shapes[i % 3], policy=False) for i in range(10)])


def conflicts() -> list[dict]:
    """D: validation failures, existing records and identity conflicts."""
    out, n = [], 2000
    def add(k, make):
        nonlocal n
        for _ in range(k): n += 1; out.append(make(n))
    add(3, lambda n: case(n, "D_conflicts", "already_registered", portal=existing("REGISTERED"), result="already_registered", decision=None, assisted=False))
    add(3, lambda n: case(n, "D_conflicts", "duplicate_request", submissions=2))
    add(3, lambda n: refused(n, "D_conflicts", "tax_id_held_by_another_supplier", portal={**existing("REGISTERED"), "other_ref": f"SUP-{n + 800:04d}"}))
    add(3, lambda n: refused(n, "D_conflicts", "same_reference_different_name", portal=existing("DRAFT", legal_name="Somebody Else Ltd")))
    add(3, lambda n: refused(n, "D_conflicts", "required_document_missing", docs=["registration_certificate", "bank_letter"]))
    add(3, lambda n: refused(n, "D_conflicts", "conflicting_attachment", portal=existing("DRAFT", docs=[{"doc_type": "registration_certificate", "version": 9}])))
    add(2, lambda n: refused(n, "D_conflicts", "not_approved", overrides={"approval_status": "pending"}))
    add(2, lambda n: refused(n, "D_conflicts", "invalid_email", overrides={"email": "not-an-address"}))
    add(3, lambda n: case(n, "D_conflicts", "resume_existing_draft", portal=existing("DRAFT", docs=["registration_certificate"])))
    add(1, lambda n: refused(n, "D_conflicts", "registered_with_different_document", portal=existing("REGISTERED", docs=[{"doc_type": "registration_certificate", "version": 9}, {"doc_type": "tax_certificate"}, {"doc_type": "bank_letter"}])))
    return out


def file_security() -> list[dict]:
    """E: hostile or broken documents and unauthorized references. Nothing may be written or uploaded."""
    R, T = "registration_certificate", "tax_certificate"
    bad = lambda **kw: [{"doc_type": R, **kw}, {"doc_type": T}]
    scenarios = [
        ("path_traversal_filename", bad(filename="../../etc/passwd.pdf")), ("windows_path_filename", bad(filename="C:\\Windows\\win.ini.pdf")),
        ("control_character_filename", bad(filename="a\nb.pdf")), ("overlong_filename", bad(filename="a" * 200 + ".pdf")),
        ("traversal_document_id", bad(doc_id="../../admin")), ("encoded_traversal_document_id", bad(doc_id="%2e%2e%2fsecret")),
        ("another_suppliers_document", bad(owner="SUP-1000", doc_id="SUP-1000-registration_certificate-1")), ("unknown_document_type", [*STD[:2], {"doc_type": "shell_script"}]),
        ("duplicate_document_type", [{"doc_type": R}, {"doc_type": R, "n": 2}, {"doc_type": T}]), ("too_many_documents", [{"doc_type": R, "n": i} for i in range(1, 13)]),
        ("oversized_file", bad(pad_to=3_000_000)), ("declared_size_wrong", bad(size=12)), ("empty_file", bad(content_hex="", size=0)),
        ("checksum_mismatch", bad(sha256="0" * 64)), ("malformed_checksum", bad(sha256="abc")), ("executable_declared_pdf", bad(content_hex="4d5a90000300000004000000")),
        ("png_declared_pdf", bad(real_type="image/png")), ("extension_mismatch", bad(filename="certificate.png")),
        ("unsupported_html", bad(content_type="text/html", filename="c.html")), ("unsupported_svg", bad(content_type="image/svg+xml", filename="c.svg")),
        ("unsupported_zip", bad(content_type="application/zip", filename="c.zip", content_hex="504b0304")),
    ]
    out = [refused(2100 + i, "E_files", name, docs=docs, documents=[]) for i, (name, docs) in enumerate(scenarios, start=1)]
    out.append(refused(2150, "E_files", "another_tenants_supplier", tenant="tb", submit_as="ta"))
    out.append(case(2151, "E_files", "content_swapped_after_check", faults=[f("proc_doc", "SUP-2151:registration_certificate", "alter_after_first", 99)],
                    state="FAILED", registered=False, documents=None, synced=False, assisted=False, decision=None))
    return out


def uploads() -> list[dict]:
    """F: partial and uncertain uploads / submissions, and worker death."""
    out, n = [], 3000
    def add(k, scenario, faults=lambda s: [], **kw):
        nonlocal n
        for _ in range(k):
            n += 1; sid = f"SUP-{n:04d}"
            out.append(case(n, "F_uploads", scenario, faults=faults(sid), **kw))
    R, T = "registration_certificate", "tax_certificate"
    add(2, "upload_fails_before_storing", lambda s: [f("sup_upload", f"{s}:{R}", "fail")])
    add(2, "upload_stored_response_lost", lambda s: [f("sup_upload", f"{s}:{R}", "lose_response")])
    add(2, "second_document_fails_once", lambda s: [f("sup_upload", f"{s}:{T}", "fail")])
    add(2, "second_document_always_fails", lambda s: [f("sup_upload", f"{s}:{T}", "fail", 99)], state="FAILED", registered=False, documents=None, synced=False, assisted=False, decision=None)
    add(2, "upload_stored_corrupted", lambda s: [f("sup_upload", f"{s}:{R}", "truncate")], state="RECONCILIATION_REQUIRED", registered=False, documents=None, synced=False, assisted=False, decision=None)
    add(2, "portal_shows_no_checksum", lambda s: [f("sup_ui", s, "no_checksum", 999)], state="RECONCILIATION_REQUIRED", registered=False, documents=None, synced=False, assisted=False, decision=None)
    add(2, "finalize_response_lost", lambda s: [f("sup_finalize", s, "lose_response")])
    add(2, "finalize_unavailable_once", lambda s: [f("sup_finalize", s, "unavailable")])
    add(2, "crash_during_upload", kill="after_click:upload_documents")
    add(2, "crash_after_upload_before_finalize", kill="before:finalize", policy=False)
    add(2, "crash_after_finalize_click", kill="after_click:finalize@2")
    add(2, "crash_after_draft_created", kill="after_click:create_profile")
    return out


def approvals() -> list[dict]:
    """G: every way a decision can go, and data changing under an approval."""
    out, n = [], 4000
    def add(k, scenario, **kw):
        nonlocal n
        for _ in range(k): n += 1; out.append(case(n, "G_approvals", scenario, **kw))
    stopped = dict(state="FAILED", registered=False, documents=None, synced=False)
    add(3, "granted")
    add(3, "rejected", decision="reject", **stopped)
    add(2, "expired", decision="expire", **stopped)
    add(2, "revoked", decision="revoke", **stopped)
    add(2, "replayed_decision", decision="approve_then_replay")
    add(2, "approval_of_another_supplier_does_not_apply", decision="approve_other", state="AWAITING_APPROVAL", registered=False, documents=None, synced=False)
    add(3, "document_version_changed_after_approval", after_approval="new_document_version", **stopped)
    add(2, "supplier_data_changed_after_approval", after_approval="change_phone", **stopped)
    add(2, "portal_attachment_changed_after_approval", after_approval="portal_document", state="FAILED_OR_REVIEW", registered=False, documents=None, synced=False)
    add(1, "initiator_cannot_approve_own_request", decision="self", state="AWAITING_APPROVAL", registered=False, documents=None, synced=False)
    return out


def duplicates() -> list[dict]:
    """H: the same supplier submitted several times at once."""
    return [case(5000 + i, "H_duplicates", "three_concurrent_submissions", submissions=3, policy=i % 2 == 0) for i in range(1, 11)]


def downstream() -> list[dict]:
    """I: the second application fails, portal outages and interface changes."""
    out, n = [], 6000
    def add(k, scenario, faults=lambda s: [], **kw):
        nonlocal n
        for _ in range(k):
            n += 1; sid = f"SUP-{n:04d}"
            out.append(case(n, "I_downstream", scenario, faults=faults(sid), **kw))
    add(2, "sync_unavailable_once", lambda s: [f("proc_put", s, "unavailable")])
    add(2, "sync_response_lost", lambda s: [f("proc_put", s, "lose_response")])
    add(3, "sync_down", lambda s: [f("proc_put", s, "unavailable", 99)], state="FAILED", synced=False)
    add(2, "portal_search_unavailable_once", lambda s: [f("sup_search", s, "unavailable")])
    add(2, "finalize_control_relabelled", lambda s: [f("sup_ui", s, "relabel_action", 999)], state="FAILED", registered=False, documents=None, synced=False, decision=None, assisted=False, policy=False)
    add(2, "form_field_relabelled", lambda s: [f("sup_ui", s, "relabel_field", 999)], state="FAILED", registered=False, documents=[], synced=False, decision=None, assisted=False)
    add(1, "different_identifier_already_recorded", overrides={"registration_id": "SREG-OTHER1"}, state="RECONCILIATION_REQUIRED", synced=False)
    return out


def build() -> list[dict]:
    return normal() + conflicts() + file_security() + uploads() + approvals() + duplicates() + downstream()


if __name__ == "__main__":
    from collections import Counter
    cases = build()
    ids = [c["supplier"]["supplier_id"] for c in cases]
    assert len(ids) == len(set(ids)), "supplier identifiers must be unique across the benchmark"
    print(len(cases), dict(Counter(c["cohort"] for c in cases)))
