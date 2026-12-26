"""Deterministic registry of versioned connector definitions.

A connector is DATA: which application it speaks to, which operations / page paths a workflow may use on it, which credential references it needs and how outcomes are verified.
It cannot carry code, shell commands, scripts, destinations or credential values. A published (id, version) can never be redefined; change = new version."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from pilot.resolution.models import Outcome
from pilot.workflows.models import ApiRequestStep, BrowserSessionStep, DocumentCheckStep, OpClick, OpLogin, OpLookupCustomer, OpLookupRecord, OpLookupSupplier, OpNavigate, OpUploadDocuments

SECRET_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,40}$")


class ConnectorError(Exception):
    pass


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ApiOperation(_Strict):
    name: str
    method: Literal["GET", "PUT", "POST", "PATCH"]
    path: str                                                        # template; placeholder names are not significant
    consequence: Literal["read", "mutating"] = "read"
    idempotency: Literal["none", "natural_key", "optimistic_version"] = "none"
    verification: Literal["none", "read_back"] = "read_back"


class ConnectorDefinition(_Strict):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,47}$")
    version: int = Field(ge=1)
    application: str
    kind: Literal["api", "browser"]
    credentials: tuple[str, ...]                                      # keys a connection must supply as secret REFERENCES
    methods: tuple[str, ...] = ()
    operations: tuple[ApiOperation, ...] = ()
    paths: tuple[str, ...] = ()                                       # browser: pages a step may navigate to
    commit_paths: tuple[str, ...] = ()                                # browser: form targets a committing click may post to
    health_path: str = "/health"
    verification: Literal["read_back", "field_readback"] = "read_back"
    mapped_consequential: bool = False                                # may an operator-mapped control take part in a mutation on this application?
    recovery: tuple[str, ...] = ()                                    # recovery policies the application supports
    upload_path: str | None = None                                    # browser: the only form target that may receive documents

    @property
    def ref(self) -> str:
        return f"{self.id}@{self.version}"


REGISTRY: dict[str, ConnectorDefinition] = {}


def register(c: ConnectorDefinition) -> None:
    if REGISTRY.setdefault(c.ref, c) != c: raise ConnectorError(f"connector {c.ref} is published and immutable; register a new version")


def get(ref: str) -> ConnectorDefinition:
    try: return REGISTRY[ref]
    except KeyError: raise ConnectorError(f"unknown connector {ref!r}") from None


def _shape(path: str) -> str:
    return re.sub(r"\{[a-z_][a-z0-9_]*\}", "{}", path)


def step_errors(c: ConnectorDefinition, step: ApiRequestStep | BrowserSessionStep | DocumentCheckStep) -> list[str]:
    """Why this workflow step may not run on a connection of this connector ([] = allowed)."""
    if isinstance(step, DocumentCheckStep):
        if c.kind == "api" and any(o.method == "GET" and _shape(o.path) == _shape(step.content_path) for o in c.operations): return []
        return [f"GET {step.content_path} is not a document operation of connector {c.ref}"]
    if isinstance(step, ApiRequestStep):
        if c.kind != "api": return [f"connector {c.ref} is a browser connector; api.request is not supported"]
        op = next((o for o in c.operations if o.method == step.method and _shape(o.path) == _shape(step.path)), None)
        if op is None: return [f"{step.method} {step.path} is not an operation of connector {c.ref}"]
        if op.consequence == "mutating" and step.mutation != "mutating": return [f"operation {op.name} is consequential; the step must be classified mutating"]
        return []
    if c.kind != "browser": return [f"connector {c.ref} is an API connector; browser.session is not supported"]
    errors = []
    for a in step.actions:
        path = (a.path if isinstance(a, (OpNavigate, OpLogin)) else a.search_path if isinstance(a, OpLookupRecord) else "/customers" if isinstance(a, OpLookupCustomer)
                else "/suppliers" if isinstance(a, OpLookupSupplier) else None)
        if isinstance(a, OpUploadDocuments):
            if c.upload_path is None: errors.append(f"connector {c.ref} does not accept documents")
            if step.mutation != "mutating": errors.append("an upload requires a mutating step")
        if path is not None and path not in c.paths: errors.append(f"path {path} is not declared by connector {c.ref}")
        if isinstance(a, OpClick) and a.commits:
            if a.commit_path not in c.commit_paths: errors.append(f"commit target {a.commit_path} is not declared by connector {c.ref}")
            if step.mutation != "mutating": errors.append("a committing click requires a mutating step")
    return errors


def mapped_commit_preview(connector_ref: str, traces: list[dict]) -> list[dict]:
    """Fields about to be submitted through an operator mapping. Raises when the application cannot independently show what was stored in them."""
    preview = [{"field": t.get("target"), "control": t.get("chosen"), "mapping_id": t["mapping"].get("id"), "mapping_version": t["mapping"].get("version")}
               for t in traces if t.get("outcome") == Outcome.RESOLVED.value and t.get("mapping") and not t["mapping"].get("failure")]
    connector = REGISTRY.get(connector_ref)
    if preview and (connector is None or not connector.mapped_consequential):
        raise ConnectorError(f"an operator-mapped field cannot be verified on connector {connector_ref}; automatic submission is not allowed")
    return preview


def config_errors(c: ConnectorDefinition, *, base_origin: str, allowed_methods: list[str], secret_refs: dict, allowed_origins: set[str], secret_grants: set[str]) -> list[str]:
    """Validate a connection configuration: approved destination, permitted methods, granted credential references only."""
    errors = []
    if base_origin not in allowed_origins: errors.append("origin is not approved for this deployment")
    for m in allowed_methods:
        if m not in c.methods: errors.append(f"method {m} is not permitted by connector {c.ref}")
    for key in c.credentials:
        if key not in secret_refs: errors.append(f"missing credential reference {key!r}")
    for key, name in secret_refs.items():
        if key not in c.credentials: errors.append(f"unexpected credential reference {key!r}")
        elif not isinstance(name, str) or not SECRET_NAME.match(name): errors.append(f"credential reference {key!r} is not a valid secret name")
        elif name not in secret_grants: errors.append(f"secret {name} is not granted to this tenant")
    return errors


# ---- published definitions ---------------------------------------------------------------------------------------
register(ConnectorDefinition(id="sandbox_crm", version=1, application="Source CRM (REST)", kind="api", credentials=("bearer",), methods=("GET", "PUT"), operations=(
    ApiOperation(name="get_customer", method="GET", path="/customers/{id}"),
    ApiOperation(name="get_sync_state", method="GET", path="/customers/{id}/sync"),
    ApiOperation(name="set_external_ref", method="PUT", path="/customers/{id}/external-ref", consequence="mutating", idempotency="natural_key"),
)))
register(ConnectorDefinition(id="legacy_portal", version=1, application="Legacy registration portal", kind="browser", credentials=("username", "password"), methods=("GET", "PUT"),
    paths=("/login", "/customers", "/register"), commit_paths=("/register",), verification="field_readback", mapped_consequential=True, recovery=("deterministic", "operator_mapping")))
register(ConnectorDefinition(id="order_management", version=1, application="Order management system (REST)", kind="api", credentials=("bearer",), methods=("GET", "PUT"), operations=(
    ApiOperation(name="get_order", method="GET", path="/orders/{id}"),
    ApiOperation(name="get_fulfillment", method="GET", path="/orders/{id}/fulfillment"),
    ApiOperation(name="set_fulfillment", method="PUT", path="/orders/{id}/fulfillment", consequence="mutating", idempotency="optimistic_version"),
)))
register(ConnectorDefinition(id="procurement", version=1, application="Procurement source system (REST)", kind="api", credentials=("bearer",), methods=("GET", "PUT"), operations=(
    ApiOperation(name="get_supplier", method="GET", path="/suppliers/{id}"),
    ApiOperation(name="list_documents", method="GET", path="/suppliers/{id}/documents"),
    ApiOperation(name="get_document", method="GET", path="/suppliers/{id}/documents/{doc_id}/content"),
    ApiOperation(name="get_registration", method="GET", path="/suppliers/{id}/registration"),
    ApiOperation(name="set_registration", method="PUT", path="/suppliers/{id}/registration", consequence="mutating", idempotency="natural_key"),
)))
register(ConnectorDefinition(id="supplier_portal", version=1, application="Legacy supplier portal", kind="browser", credentials=("username", "password"), methods=("GET",),
    paths=("/login", "/suppliers", "/suppliers/new"), commit_paths=("/suppliers/draft", "/suppliers/contact", "/suppliers/finalize"), upload_path="/suppliers/documents",
    verification="field_readback"))
register(ConnectorDefinition(id="warehouse_portal", version=1, application="Warehouse fulfillment portal", kind="browser", credentials=("username", "password"), methods=("GET",),
    paths=("/login", "/shipments"), commit_paths=("/shipments/ack",), verification="read_back"))
