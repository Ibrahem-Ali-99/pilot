"""Second production workflow: synchronize warehouse fulfilment into the order management system, then acknowledge it in the warehouse portal.

OMS (REST) -> validate -> warehouse portal (browser) -> compare quantities -> typed branch -> update OMS -> verify -> acknowledge -> verify.
Branches: no_shipment | conflict | already_synced | ack_only | full | partial. Anything not positively classified is a conflict."""
from __future__ import annotations

from typing import Any

from pilot.workflows.models import WorkflowDefinition

ref = lambda r: {"ref": r}
lit = lambda v: {"literal": v}
cmp = lambda op, left, right=None: {"op": op, "left": ref(left), **({"right": right} if right is not None else {})}
ALL = lambda *c: {"all": list(c)}
ANY = lambda *c: {"any": list(c)}

ORDER = "steps.fetch_order.output.order"
OMS = "steps.fetch_state.output"
# Explicit lists: a status that is not here, including a new one, stops for review.
# Each status allows only the quantities that agree with it (see the decide step); any other status stops.
SHIPMENT_STATES = ["Shipped", "Partially shipped", "Picking"]
ACK_STATES = ["Acknowledged", "Not acknowledged"]
SYNC_STATES = ["PENDING", "PARTIAL", "SYNCED"]
WH = "steps.lookup_shipment.output.shipment"
CMP = "steps.compare.output.quantities"
BRANCH = "steps.decide.output.branch"
branch_in = lambda *labels: cmp("in", BRANCH, lit(list(labels)))
# A shipment someone already acknowledged is recorded and verified, never acknowledged a second time.
UNACKNOWLEDGED = cmp("eq", f"{WH}.record.ack", lit("Not acknowledged"))
RETRY = {"max_attempts": 3, "backoff_base_s": 0.5, "backoff_max_s": 4}
STATE_FIELDS = {"sync_status": "sync_status", "shipment_ref": "shipment_ref", "fulfilled_units": "fulfilled_units", "version": "version"}


def _lookup() -> list[dict[str, Any]]:
    return [{"op": "login", "username_secret": "WH_USER", "password_secret": "WH_PASSWORD", "success_path": "/shipments"},
            {"op": "lookup_record", "search_path": "/shipments", "search_label": "Order number", "key": ref("input.order_id"), "key_field": "order_id",
             "fields": {"order_id": "Order number", "shipment_ref": "Shipment reference", "status": "Shipment status", "ack": "Acknowledgement"}, "store_as": "shipment"}]


def definition_dict() -> dict[str, Any]:
    def get(sid: str, desc: str, deps: list[str], path: str, **kw: Any) -> dict[str, Any]:
        return {"id": sid, "action": "api.request", "description": desc, "connection": "oms", "method": "GET", "path": path,
                "path_params": {"oid": ref("input.order_id")}, "depends_on": deps, "retry": RETRY, **kw}

    def browse(sid: str, desc: str, deps: list[str], **kw: Any) -> dict[str, Any]:
        return {"id": sid, "action": "browser.session", "description": desc, "connection": "warehouse", "depends_on": deps, "retry": RETRY,
                "timeout": {"step_timeout_s": 60}, "actions": _lookup(), **kw}

    read_state = lambda sid, deps, **kw: get(sid, "Read OMS fulfilment state", deps, "/orders/{oid}/fulfillment", output_map=STATE_FIELDS, **kw)

    return {
        "workflow_id": "sync_fulfillment", "name": "Synchronize warehouse fulfilment into order management",
        "business_key": ref("input.order_id"),
        "input_schema": {"order_id": {"type": "string", "pattern": r"ORD-\d{5}", "max_length": 16}},
        "output_schema": {"result": {"type": "string"}},
        "outputs": {"result": ref(BRANCH)},
        "execution_timeout_s": 240,
        "steps": [
            get("fetch_order", "Retrieve the order", [], "/orders/{oid}", output_map={"order": "*"},
                response_fields={"order_id": "string", "status": "string", "lines": "array"}),
            {"id": "validate_order", "action": "control.validate", "depends_on": ["fetch_order"], "failure_message": "order is not an approved order with the requested identifier",
             "assertions": [cmp("eq", f"{ORDER}.order_id", ref("input.order_id")), cmp("eq", f"{ORDER}.status", lit("approved"))]},
            read_state("fetch_state", ["validate_order"]),
            browse("lookup_shipment", "Read the shipment from the warehouse portal", ["validate_order"]),
            {"id": "compare", "action": "data.transform", "depends_on": ["fetch_order", "lookup_shipment"], "when": cmp("eq", f"{WH}.status", lit("found")),
             "transforms": {"quantities": {"op": "compare_quantities", "ordered": ref(f"{ORDER}.lines"), "fulfilled": ref(f"{WH}.lines")}}},
            {"id": "decide", "action": "control.branch", "depends_on": ["fetch_state", "lookup_shipment", "compare"], "default": "conflict", "cases": [
                ["no_shipment", cmp("eq", f"{WH}.status", lit("absent"))],
                ["conflict", cmp("ne", f"{WH}.status", lit("found"))],
                ["conflict", cmp("not_in", f"{WH}.record.status", lit(SHIPMENT_STATES))],
                ["conflict", cmp("not_in", f"{WH}.record.ack", lit(ACK_STATES))],
                ["conflict", cmp("not_in", f"{OMS}.sync_status", lit(SYNC_STATES))],
                ["conflict", cmp("eq", f"{CMP}.outcome", lit("conflict"))],
                ["conflict", ALL(cmp("eq", f"{WH}.record.status", lit("Partially shipped")), cmp("ne", f"{CMP}.outcome", lit("partial")))],
                ["conflict", ALL(cmp("eq", f"{WH}.record.status", lit("Picking")),
                                 ANY(cmp("ne", f"{CMP}.outcome", lit("none")), cmp("ne", f"{OMS}.sync_status", lit("PENDING")), cmp("gt", f"{OMS}.fulfilled_units", lit(0))))],
                ["conflict", ANY(ALL(cmp("exists", f"{OMS}.shipment_ref"), cmp("ne", f"{OMS}.shipment_ref", ref(f"{WH}.record.shipment_ref"))),
                                 ALL(cmp("eq", f"{OMS}.sync_status", lit("SYNCED")), cmp("ne", f"{CMP}.outcome", lit("full"))),
                                 cmp("gt", f"{OMS}.fulfilled_units", ref(f"{CMP}.fulfilled_units")))],
                ["no_shipment", cmp("eq", f"{CMP}.outcome", lit("none"))],
                ["already_synced", ANY(ALL(cmp("eq", f"{CMP}.outcome", lit("full")), cmp("eq", f"{OMS}.sync_status", lit("SYNCED")), cmp("eq", f"{WH}.record.ack", lit("Acknowledged"))),
                                       ALL(cmp("eq", f"{CMP}.outcome", lit("partial")), cmp("eq", f"{OMS}.sync_status", lit("PARTIAL")), cmp("eq", f"{OMS}.fulfilled_units", ref(f"{CMP}.fulfilled_units"))))],
                ["ack_only", ALL(cmp("eq", f"{CMP}.outcome", lit("full")), cmp("eq", f"{OMS}.sync_status", lit("SYNCED")))],
                ["full", cmp("eq", f"{CMP}.outcome", lit("full"))],
                ["partial", cmp("eq", f"{CMP}.outcome", lit("partial"))]]},
            {"id": "stop_conflict", "action": "control.stop", "depends_on": ["decide"], "when": branch_in("conflict"), "outcome": "failed", "category": "CONFLICT",
             "message": "order and shipment records are inconsistent; human review required"},
            read_state("read_state", ["validate_order"]),
            browse("preflight_ack", "Confirm the acknowledgement can be performed before anything is written", ["decide"], when=ALL(branch_in("full"), UNACKNOWLEDGED),
                   actions=[*_lookup(), {"op": "wait_for", "kind": "button_present", "pattern": "Acknowledge sync"}]),
            {"id": "update_oms", "action": "api.request", "description": "Record the verified fulfilment in the order system", "connection": "oms", "method": "PUT",
             "path": "/orders/{oid}/fulfillment", "path_params": {"oid": ref("input.order_id")}, "depends_on": ["decide", "preflight_ack"], "when": branch_in("full", "partial"), "mutation": "mutating",
             "json_body": {"outcome": ref(f"{CMP}.outcome"), "shipment_ref": ref(f"{WH}.record.shipment_ref"), "lines": ref(f"{WH}.lines"), "expected_version": ref(f"{OMS}.version")},
             "idempotency": {"strategy": "natural_key", "business_key": ref("input.order_id")}, "verification_step": "verify_oms",
             "retry": {"max_attempts": 4, "backoff_base_s": 0.5, "backoff_max_s": 6, "retry_on": ["NETWORK", "TRANSIENT", "RATE_LIMITED"]},
             "reconcile": {"read_step": "read_state",
                           "committed_when": ALL(cmp("eq", "steps.read_state.output.shipment_ref", ref(f"{WH}.record.shipment_ref")),
                                                 cmp("eq", "steps.read_state.output.fulfilled_units", ref(f"{CMP}.fulfilled_units"))),
                           "absent_when": cmp("eq", "steps.read_state.output.version", ref(f"{OMS}.version")), "adopt": {}}},
            read_state("oms_readback", ["update_oms"], when=branch_in("full", "partial", "ack_only")),
            {"id": "verify_oms", "action": "verify.check", "depends_on": ["oms_readback"], "when": branch_in("full", "partial", "ack_only"),
             "failure_message": "order system does not reflect the warehouse shipment",
             "checks": [cmp("eq", "steps.oms_readback.output.shipment_ref", ref(f"{WH}.record.shipment_ref")),
                        cmp("eq", "steps.oms_readback.output.fulfilled_units", ref(f"{CMP}.fulfilled_units")),
                        ANY(ALL(cmp("eq", f"{CMP}.outcome", lit("full")), cmp("eq", "steps.oms_readback.output.sync_status", lit("SYNCED"))),
                            ALL(cmp("eq", f"{CMP}.outcome", lit("partial")), cmp("eq", "steps.oms_readback.output.sync_status", lit("PARTIAL"))))]},
            browse("lookup_recon", "On-demand portal read used only for reconciliation", ["validate_order"]),
            browse("ack_warehouse", "Acknowledge the synchronisation in the warehouse portal", ["verify_oms"], when=ALL(branch_in("full", "ack_only"), UNACKNOWLEDGED), mutation="mutating",
                   actions=[*_lookup(), {"op": "click", "target": {"by": "role", "role": "button", "name": "Acknowledge sync"}, "commits": True, "commit_path": "/shipments/ack"},
                            {"op": "observe_submit_result", "store_as": "submit", "success_url_pattern": r"/shipments/\d+$"}],
                   idempotency={"strategy": "read_before_write", "business_key": ref("input.order_id")}, verification_step="verify_ack",
                   retry={"max_attempts": 3, "backoff_base_s": 1, "backoff_max_s": 8, "retry_on": ["NETWORK", "TRANSIENT"]},
                   reconcile={"read_step": "lookup_recon", "committed_when": cmp("eq", "steps.lookup_recon.output.shipment.record.ack", lit("Acknowledged")),
                              "absent_when": cmp("eq", "steps.lookup_recon.output.shipment.record.ack", lit("Not acknowledged")), "adopt": {}}),
            browse("ack_readback", "Independent read-back of the acknowledgement", ["ack_warehouse"], when=branch_in("full", "ack_only")),
            {"id": "verify_ack", "action": "verify.check", "depends_on": ["ack_readback"], "when": branch_in("full", "ack_only"), "failure_message": "acknowledgement not established",
             "checks": [cmp("eq", "steps.ack_readback.output.shipment.record.ack", lit("Acknowledged")),
                        cmp("eq", "steps.ack_readback.output.shipment.record.shipment_ref", ref(f"{WH}.record.shipment_ref"))]},
        ],
    }


def definition() -> WorkflowDefinition:
    return WorkflowDefinition.model_validate(definition_dict())
