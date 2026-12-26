"""The first production workflow: register an approved CRM customer in the legacy portal and sync the CRM."""
from __future__ import annotations

from pilot.workflows.models import WorkflowDefinition
from pilot.workflows.rules import EMAIL, printable

FIELDS = ["source_id", "name", "email", "phone", "company", "category", "address"]
C = lambda f: {"ref": f"steps.fetch_customer.output.customer.{f}"}
ref = lambda r: {"ref": r}
lit = lambda v: {"literal": v}
EXPECTED = {f: C(f) for f in FIELDS}
LABELS = {"source_id": "External source identifier", "name": "Full name", "email": "Email", "phone": "Phone", "company": "Company name", "category": "Customer category", "address": "Address"}


def _login():
    return {"op": "login", "username_secret": "PORTAL_USER", "password_secret": "PORTAL_PASSWORD"}


def _lookup(store="existing"):
    return {"op": "lookup_customer", "source_id": C("source_id"), "email": C("email"), "expected": EXPECTED, "store_as": store}


def definition_dict() -> dict:
    crm_get = lambda sid, desc, deps, **kw: {"id": sid, "action": "api.request", "description": desc, "connection": "crm", "method": "GET", "path": "/customers/{cid}" + kw.pop("suffix", ""),
                                             "path_params": {"cid": ref("input.customer_id")}, "depends_on": deps, **kw}
    return {
        "workflow_id": "register_customer", "name": "Register approved CRM customer in legacy portal",
        "description": "CRM -> validate -> portal lookup -> (register | link) -> readback verify -> CRM external ref -> verify",
        "business_key": ref("input.customer_id"),
        "input_schema": {"customer_id": {"type": "string", "pattern": r"SRC-\d{4}", "max_length": 16}},
        "output_schema": {"registration_id": {"type": "string", "pattern": r"REG-\d{6}"}, "crm_external_ref": {"type": "string"}, "path": {"type": "string"}},
        "outputs": {"registration_id": ref("steps.verify_registration.output.registration_id"), "crm_external_ref": ref("steps.verify_crm.output.external_ref"), "path": ref("steps.decide.output.branch")},
        "execution_timeout_s": 240,
        "steps": [
            crm_get("fetch_customer", "Retrieve approved customer", [], retry={"max_attempts": 3, "backoff_base_s": 0.5, "backoff_max_s": 4},
                    response_fields={f: "string" for f in FIELDS + ["approval_status"]}, output_map={"customer": "*"}),
            {"id": "validate_customer", "action": "control.validate", "depends_on": ["fetch_customer"], "failure_message": "customer data invalid or not approved",
             "assertions": [
                 {"op": "eq", "left": C("approval_status"), "right": lit("approved")},
                 {"op": "eq", "left": C("source_id"), "right": ref("input.customer_id")},
                 {"op": "matches", "left": C("email"), "right": lit(EMAIL)},
                 {"op": "matches", "left": C("phone"), "right": lit(r"[+0-9][0-9 ()\-]{6,24}")},
                 {"op": "in", "left": C("category"), "right": lit(["Retail", "Wholesale", "Enterprise", "Government"])},
                 {"op": "matches", "left": C("name"), "right": lit(printable(2, 80))}, {"op": "matches", "left": C("company"), "right": lit(printable(2, 200))}, {"op": "matches", "left": C("address"), "right": lit(printable(5, 200))}]},
            {"id": "lookup_existing", "action": "browser.session", "connection": "portal", "depends_on": ["validate_customer"], "description": "Search portal for the stable business identifier",
             "retry": {"max_attempts": 3, "backoff_base_s": 0.5, "backoff_max_s": 4}, "timeout": {"step_timeout_s": 60}, "actions": [_login(), _lookup()]},
            {"id": "decide", "action": "control.branch", "depends_on": ["lookup_existing"], "default": "conflict", "cases": [
                ["register", {"op": "eq", "left": ref("steps.lookup_existing.output.existing.status"), "right": lit("absent")}],
                ["link", {"all": [{"op": "eq", "left": ref("steps.lookup_existing.output.existing.status"), "right": lit("match")},
                                  {"op": "eq", "left": ref("steps.lookup_existing.output.existing.active"), "right": lit(True)}]}]]},
            {"id": "stop_conflict", "action": "control.stop", "depends_on": ["decide"], "outcome": "failed", "category": "CONFLICT",
             "message": "existing portal record conflicts with CRM data, is inactive or is ambiguous; human review required",
             "when": {"op": "eq", "left": ref("steps.decide.output.branch"), "right": lit("conflict")}},
            {"id": "lookup_recon", "action": "browser.session", "connection": "portal", "depends_on": ["validate_customer"], "description": "On-demand read used only for reconciliation",
             "retry": {"max_attempts": 3, "backoff_base_s": 0.5, "backoff_max_s": 4}, "timeout": {"step_timeout_s": 60}, "actions": [_login(), _lookup()]},
            {"id": "register", "action": "browser.session", "connection": "portal", "depends_on": ["decide"], "mutation": "mutating", "description": "Register customer through the portal UI",
             "when": {"op": "eq", "left": ref("steps.decide.output.branch"), "right": lit("register")},
             "idempotency": {"strategy": "read_before_write", "business_key": ref("input.customer_id")}, "verification_step": "verify_registration",
             "retry": {"max_attempts": 3, "backoff_base_s": 1, "backoff_max_s": 8, "retry_on": ["NETWORK", "TRANSIENT"]}, "timeout": {"step_timeout_s": 60},
             "reconcile": {"read_step": "lookup_recon", "committed_when": {"op": "eq", "left": ref("steps.lookup_recon.output.existing.status"), "right": lit("match")},
                           "absent_when": {"op": "eq", "left": ref("steps.lookup_recon.output.existing.status"), "right": lit("absent")},
                           "adopt": {"registration_id": ref("steps.lookup_recon.output.existing.registration_id")}},
             "actions": [_login(), {"op": "navigate", "path": "/register"},
                         *[({"op": "select", "target": {"by": "label", "name": LABELS[f]}, "value": C(f)} if f == "category" else {"op": "fill", "target": {"by": "label", "name": LABELS[f]}, "value": C(f)}) for f in FIELDS],
                         {"op": "click", "target": {"by": "role", "role": "button", "name": "Register customer"}, "commits": True},
                         {"op": "observe_submit_result", "store_as": "submit"}]},
            {"id": "readback", "action": "browser.session", "connection": "portal", "depends_on": ["decide", "register"], "description": "Independent read-back after register/link",
             "when": {"op": "ne", "left": ref("steps.decide.output.branch"), "right": lit("conflict")},
             "retry": {"max_attempts": 3, "backoff_base_s": 0.5, "backoff_max_s": 4}, "timeout": {"step_timeout_s": 60}, "actions": [_login(), _lookup()]},
            {"id": "verify_registration", "action": "verify.check", "depends_on": ["readback"], "failure_message": "portal record not established as correct and unique",
             "checks": [{"op": "eq", "left": ref("steps.readback.output.existing.status"), "right": lit("match")},
                        {"op": "eq", "left": ref("steps.readback.output.existing.matches"), "right": lit(1)},
                        {"op": "matches", "left": ref("steps.readback.output.existing.registration_id"), "right": lit(r"REG-\d{6}")}],
             "output_map": {"registration_id": ref("steps.readback.output.existing.registration_id")}},
            crm_get("read_crm_sync", "On-demand CRM read for reconciliation", ["verify_registration"], suffix="/sync", output_map={"external_ref": "external_ref", "synchronized": "synchronized"},
                    retry={"max_attempts": 3, "backoff_base_s": 0.5, "backoff_max_s": 4}),
            {"id": "update_crm", "action": "api.request", "connection": "crm", "method": "PUT", "path": "/customers/{cid}/external-ref", "path_params": {"cid": ref("input.customer_id")},
             "json_body": {"external_ref": ref("steps.verify_registration.output.registration_id")}, "depends_on": ["verify_registration"], "mutation": "mutating",
             "idempotency": {"strategy": "natural_key", "business_key": ref("input.customer_id")}, "verification_step": "verify_crm",
             "retry": {"max_attempts": 4, "backoff_base_s": 0.5, "backoff_max_s": 6, "retry_on": ["NETWORK", "TRANSIENT", "RATE_LIMITED"]},
             "reconcile": {"read_step": "read_crm_sync", "committed_when": {"op": "eq", "left": ref("steps.read_crm_sync.output.external_ref"), "right": ref("steps.verify_registration.output.registration_id")},
                           "absent_when": {"op": "not_exists", "left": ref("steps.read_crm_sync.output.external_ref")}, "adopt": {}}},
            crm_get("crm_readback", "Read CRM state after update", ["update_crm"], suffix="/sync", output_map={"external_ref": "external_ref", "synchronized": "synchronized"},
                    retry={"max_attempts": 3, "backoff_base_s": 0.5, "backoff_max_s": 4}),
            {"id": "verify_crm", "action": "verify.check", "depends_on": ["crm_readback"], "failure_message": "CRM not synchronized with verified portal id",
             "checks": [{"op": "eq", "left": ref("steps.crm_readback.output.external_ref"), "right": ref("steps.verify_registration.output.registration_id")},
                        {"op": "eq", "left": ref("steps.crm_readback.output.synchronized"), "right": lit(True)}],
             "output_map": {"external_ref": ref("steps.crm_readback.output.external_ref")}},
        ],
    }


def definition() -> WorkflowDefinition:
    return WorkflowDefinition.model_validate(definition_dict())
