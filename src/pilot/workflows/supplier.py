"""Third production workflow: register an approved supplier and its documents in the legacy supplier portal, then record the portal's
registration identifier in the procurement system.

procurement (REST) -> validate -> check documents -> portal lookup -> typed branch -> draft -> contact -> upload -> verify ->
approved finalization -> verify -> sync identifier -> verify.
Branches: registered (new or resumed draft) | already_registered | conflict. Anything not positively classified is a conflict."""
from __future__ import annotations

from typing import Any

from pilot.workflows.models import WorkflowDefinition
from pilot.workflows.rules import EMAIL, TAX_ID, printable

ref = lambda r: {"ref": r}
lit = lambda v: {"literal": v}
cmp = lambda op, left, right=None: {"op": op, "left": ref(left), **({"right": right} if right is not None else {})}
ALL = lambda *c: {"all": list(c)}
ANY = lambda *c: {"any": list(c)}

SUP = "steps.fetch_supplier.output.supplier"
FILES = "steps.check_documents.output.files"
FIRST = "steps.lookup_portal.output.portal"
FINAL = "steps.read_registration.output.portal"
BRANCH = "steps.decide.output.branch"
WRITE = cmp("eq", BRANCH, lit("registered"))
RETRY = {"max_attempts": 3, "backoff_base_s": 0.5, "backoff_max_s": 4}
IDENTITY = ["legal_name", "trading_name", "tax_id", "country"]
CONTACT = ["contact_name", "email", "phone", "address"]
DOC_TYPES = ["registration_certificate", "tax_certificate", "bank_letter", "insurance_certificate"]
REQUIRED = ["registration_certificate", "tax_certificate"]
CONTENT = "/suppliers/{id}/documents/{doc_id}/content"
LOGIN = {"op": "login", "username_secret": "SUP_USER", "password_secret": "SUP_PASSWORD", "success_path": "/suppliers"}
APPROVAL_DATA = [SUP, FILES, "input.supplier_id"]


def _lookup(require: dict[str, str] | None = None) -> list[dict[str, Any]]:
    return [LOGIN, {"op": "lookup_supplier", "supplier": ref("input.supplier_id"), "tax_id": ref(f"{SUP}.tax_id"), "identity": {k: ref(f"{SUP}.{k}") for k in IDENTITY},
                    "contact": {k: ref(f"{SUP}.{k}") for k in CONTACT}, "documents": ref(FILES), "require": require or {}, "store_as": "portal"}]


def _fill(label: str, source: str) -> dict[str, Any]:
    return {"op": "fill", "target": {"by": "label", "name": label}, "value": ref(source)}


def _click(name: str, role: str = "button", commit_path: str | None = None) -> dict[str, Any]:
    return {"op": "click", "target": {"by": "role", "role": role, "name": name}, **({"commits": True, "commit_path": commit_path} if commit_path else {})}


def _submit(name: str, commit_path: str) -> list[dict[str, Any]]:
    return [_click(name, commit_path=commit_path), {"op": "observe_submit_result", "store_as": "submit", "success_url_pattern": r"/suppliers/\d+$"}]


def definition_dict() -> dict[str, Any]:
    def api(sid: str, desc: str, deps: list[str], path: str, **kw: Any) -> dict[str, Any]:
        return {"id": sid, "action": "api.request", "description": desc, "connection": "procurement", "method": "GET", "path": path,
                "path_params": {"sid": ref("input.supplier_id")}, "depends_on": deps, "retry": RETRY, **kw}

    def browse(sid: str, desc: str, deps: list[str], actions: list[dict[str, Any]], **kw: Any) -> dict[str, Any]:
        return {"id": sid, "action": "browser.session", "description": desc, "connection": "supplier_portal", "depends_on": deps, "retry": RETRY,
                "timeout": {"step_timeout_s": 60}, "actions": actions, **kw}

    def write(sid: str, desc: str, deps: list[str], actions: list[dict[str, Any]], verify: str, committed: Any, absent: Any, **kw: Any) -> dict[str, Any]:
        return browse(sid, desc, deps, actions, mutation="mutating", idempotency={"strategy": "natural_key", "business_key": ref("input.supplier_id")},
                      verification_step=verify, reconcile={"read_step": "read_portal", "committed_when": committed, "absent_when": absent, **kw.pop("reconcile", {})}, **kw)

    portal = lambda k: f"steps.read_portal.output.portal.{k}"
    is_ = lambda left, value: cmp("eq", left, lit(value))
    registration = lambda sid, deps, **kw: api(sid, "Read the registration identifier recorded in procurement", deps, "/suppliers/{sid}/registration",
                                               output_map={"registration_id": "registration_id", "onboarding_status": "onboarding_status"}, **kw)

    return {
        "workflow_id": "register_supplier", "name": "Register an approved supplier and its documents",
        "business_key": ref("input.supplier_id"),
        "input_schema": {"supplier_id": {"type": "string", "pattern": r"SUP-\d{4}", "max_length": 8}},
        "output_schema": {"result": {"type": "string"}, "registration_id": {"type": "string"}},
        "outputs": {"result": ref(BRANCH), "registration_id": ref("steps.verify_registration.output.registration_id")},
        "execution_timeout_s": 600,
        "steps": [
            api("fetch_supplier", "Retrieve the supplier", [], "/suppliers/{sid}", output_map={"supplier": "*"},
                response_fields={"supplier_id": "string", "legal_name": "string", "tax_id": "string", "email": "string", "approval_status": "string"}),
            {"id": "validate_supplier", "action": "control.validate", "depends_on": ["fetch_supplier"],
             "failure_message": "the supplier is not an approved supplier with complete, well-formed details",
             "assertions": [cmp("eq", f"{SUP}.supplier_id", ref("input.supplier_id")), is_(f"{SUP}.approval_status", "approved"),
                            cmp("matches", f"{SUP}.email", lit(EMAIL)), cmp("matches", f"{SUP}.tax_id", lit(TAX_ID)),
                            cmp("matches", f"{SUP}.country", lit(r"[A-Z]{2}")),
                            *[cmp("matches", f"{SUP}.{k}", lit(printable(2, 120))) for k in ("legal_name", "trading_name", "contact_name", "phone", "address")]]},
            api("fetch_documents", "List the supplier's documents", ["validate_supplier"], "/suppliers/{sid}/documents", output_map={"documents": "documents"},
                response_fields={"documents": "array"}),
            {"id": "check_documents", "action": "document.check", "description": "Retrieve each document and check type, size and fingerprint", "connection": "procurement",
             "depends_on": ["fetch_documents"], "supplier": ref("input.supplier_id"), "manifest": ref("steps.fetch_documents.output.documents"), "content_path": CONTENT,
             "allowed_types": DOC_TYPES, "required_types": REQUIRED, "max_files": 10, "max_bytes": 2_000_000, "retry": RETRY, "timeout": {"step_timeout_s": 60}},
            browse("lookup_portal", "Look for the supplier in the portal", ["check_documents"], _lookup()),
            {"id": "decide", "action": "control.branch", "depends_on": ["lookup_portal"], "default": "conflict", "cases": [
                ["conflict", ANY(cmp("in", f"{FIRST}.status", lit(["conflict", "ambiguous"])), is_(f"{FIRST}.contact", "different"), is_(f"{FIRST}.profile", "unrecognized"),
                                 cmp("in", f"{FIRST}.documents", lit(["conflict", "unverifiable"])),
                                 ALL(is_(f"{FIRST}.profile", "registered"), ANY(cmp("ne", f"{FIRST}.documents", lit("complete")), cmp("ne", f"{FIRST}.contact", lit("complete")))))],
                ["already_registered", ALL(is_(f"{FIRST}.status", "match"), is_(f"{FIRST}.profile", "registered"))],
                ["registered", ANY(is_(f"{FIRST}.status", "absent"), ALL(is_(f"{FIRST}.status", "match"), is_(f"{FIRST}.profile", "draft")))]]},
            {"id": "stop_conflict", "action": "control.stop", "depends_on": ["decide"], "when": is_(BRANCH, "conflict"), "outcome": "failed", "category": "CONFLICT",
             "message": "the portal holds a different or incomplete record for this supplier; human review required"},
            browse("read_portal", "Read the current portal record", ["decide"], _lookup()),

            {"id": "claim_tax_identity", "action": "control.claim_identity", "description": "One tax number is registered for one supplier only",
             "depends_on": ["stop_conflict", "decide"], "when": WRITE, "value": ref(f"{SUP}.tax_id"), "scope": ref(f"{SUP}.country")},
            write("create_profile", "Create the supplier draft", ["claim_tax_identity", "stop_conflict", "decide"],
                  [LOGIN, {"op": "navigate", "path": "/suppliers/new"}, _fill("Supplier reference", "input.supplier_id"), _fill("Legal name", f"{SUP}.legal_name"),
                   _fill("Trading name", f"{SUP}.trading_name"), _fill("Tax number", f"{SUP}.tax_id"), _fill("Country", f"{SUP}.country"),
                   *_submit("Create supplier draft", "/suppliers/draft")],
                  "verify_uploads", is_(portal("status"), "match"), is_(portal("status"), "absent"), when=ALL(WRITE, is_(f"{FIRST}.status", "absent"))),
            write("save_contact", "Record the contact details", ["create_profile"],
                  [*_lookup(), _click("Contact details", "link"), _fill("Contact person", f"{SUP}.contact_name"), _fill("Contact email", f"{SUP}.email"),
                   _fill("Phone", f"{SUP}.phone"), _fill("Business address", f"{SUP}.address"), *_submit("Save contact details", "/suppliers/contact")],
                  "verify_uploads", is_(portal("contact"), "complete"), is_(portal("contact"), "empty"), when=ALL(WRITE, cmp("ne", f"{FIRST}.contact", lit("complete")))),
            write("upload_documents", "Attach the checked documents", ["save_contact"],
                  [*_lookup(), {"op": "upload_documents", "source": "procurement", "supplier": ref("input.supplier_id"), "documents": ref(FILES), "content_path": CONTENT}],
                  "verify_uploads", is_(portal("documents"), "complete"), is_(portal("documents"), "incomplete"), when=WRITE),
            browse("confirm_documents", "Read back the draft and its documents", ["upload_documents"], _lookup()),
            {"id": "verify_uploads", "action": "verify.check", "depends_on": ["confirm_documents"], "failure_message": "the portal record does not hold exactly the checked data and documents",
             "checks": [is_(f"steps.confirm_documents.output.portal.{k}", v) for k, v in (("status", "match"), ("contact", "complete"), ("documents", "complete"))]},

            write("finalize", "Finalize the registration", ["verify_uploads"],
                  [*_lookup({"status": "match", "contact": "complete", "documents": "complete"}), _click("Review and submit", "link"),
                   *_submit("Finalize registration", "/suppliers/finalize")],
                  "verify_registration", ALL(is_(portal("status"), "match"), is_(portal("profile"), "registered"), is_(portal("documents"), "complete")),
                  ALL(is_(portal("status"), "match"), is_(portal("profile"), "draft"), is_(portal("documents"), "complete")), when=WRITE,
                  approval_bind=[*APPROVAL_DATA, "steps.confirm_documents.output.portal.held"]),
            browse("read_registration", "Read back the registered record", ["finalize"], _lookup()),
            {"id": "verify_registration", "action": "verify.check", "depends_on": ["read_registration"], "failure_message": "the registration is not established in the portal",
             "checks": [*[is_(f"{FINAL}.{k}", v) for k, v in (("status", "match"), ("profile", "registered"), ("contact", "complete"), ("documents", "complete"))],
                        cmp("matches", f"{FINAL}.registration_id", lit(r"SREG-[A-Za-z0-9\-]{1,30}"))],
             "output_map": {"registration_id": ref(f"{FINAL}.registration_id")}},

            registration("fetch_registration", ["verify_registration"]),
            {"id": "sync_conflict", "action": "control.require_reconciliation", "depends_on": ["fetch_registration"],
             "reason": "procurement already records a different registration identifier",
             "when": ALL(cmp("exists", "steps.fetch_registration.output.registration_id"),
                         cmp("ne", "steps.fetch_registration.output.registration_id", ref("steps.verify_registration.output.registration_id")))},
            registration("read_sync", ["verify_registration"]),
            {"id": "set_registration", "action": "api.request", "description": "Record the verified identifier in procurement", "connection": "procurement", "method": "PUT",
             "path": "/suppliers/{sid}/registration", "path_params": {"sid": ref("input.supplier_id")}, "depends_on": ["sync_conflict"], "retry": RETRY,
             "when": cmp("not_exists", "steps.fetch_registration.output.registration_id"), "mutation": "mutating",
             "json_body": {"registration_id": ref("steps.verify_registration.output.registration_id")},
             "idempotency": {"strategy": "natural_key", "business_key": ref("input.supplier_id")}, "verification_step": "verify_sync",
             "approval_bind": APPROVAL_DATA,
             "reconcile": {"read_step": "read_sync",
                           "committed_when": cmp("eq", "steps.read_sync.output.registration_id", ref("steps.verify_registration.output.registration_id")),
                           "absent_when": cmp("not_exists", "steps.read_sync.output.registration_id")}},
            registration("final_sync", ["set_registration"]),
            {"id": "verify_sync", "action": "verify.check", "depends_on": ["final_sync"], "failure_message": "procurement does not record the portal's identifier",
             "checks": [cmp("eq", "steps.final_sync.output.registration_id", ref("steps.verify_registration.output.registration_id"))]},
        ],
    }


def definition() -> WorkflowDefinition:
    return WorkflowDefinition.model_validate(definition_dict())
