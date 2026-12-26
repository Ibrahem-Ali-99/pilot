"""Versioned, typed workflow contract. Data only: no code, no expressions, no shell/JS nodes."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Annotated, Any, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator

from pilot.core.errors import ErrorCategory
from pilot.resolution.models import TargetSpec
from pilot.workflows.sources import Lit as Lit, Ref as Ref, ValueSource as ValueSource
from pilot.workflows.transforms import Transform

SCHEMA_VERSION: Literal[1] = 1
ID_RE = r"^[a-z][a-z0-9_]{0,47}$"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# ---- value sources & conditions (explicit, typed, no eval) -------------------------------------------------------
class Cmp(Strict):
    op: Literal["eq", "ne", "exists", "not_exists", "in", "not_in", "gt", "ge", "lt", "le", "fields_match", "matches"]
    left: ValueSource
    right: Optional[ValueSource] = None
    keys: Optional[list[str]] = None      # fields_match: compare these keys of two mappings


class AllOf(Strict):
    all: list["Condition"] = Field(min_length=1)


class AnyOf(Strict):
    any: list["Condition"] = Field(min_length=1)


class NotOf(Strict):
    not_: "Condition" = Field(alias="not")
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


Condition = Union[Cmp, AllOf, AnyOf, NotOf]
AllOf.model_rebuild(); AnyOf.model_rebuild(); NotOf.model_rebuild()


# ---- policies ----------------------------------------------------------------------------------------------------
class RetryPolicy(Strict):
    max_attempts: int = Field(default=1, ge=1, le=10)
    backoff_base_s: float = Field(default=1.0, ge=0.1, le=60)
    backoff_max_s: float = Field(default=30.0, ge=0.1, le=600)
    retry_on: list[ErrorCategory] = Field(default_factory=lambda: [ErrorCategory.NETWORK, ErrorCategory.TRANSIENT, ErrorCategory.RATE_LIMITED, ErrorCategory.BROWSER_CRASH])

    @field_validator("retry_on")
    @classmethod
    def _no_unsafe(cls, v):
        bad = {ErrorCategory.UNCERTAIN_OUTCOME, ErrorCategory.TIMEOUT} & set(v)
        if bad:
            raise ValueError(f"categories {sorted(bad)} may follow a possible mutation and can never be blindly retried")
        return v


class TimeoutPolicy(Strict):
    step_timeout_s: float = Field(default=30.0, ge=1, le=300)


class Idempotency(Strict):
    strategy: Literal["none", "natural_key", "header_key", "read_before_write"] = "none"
    business_key: Optional[ValueSource] = None     # stable business identifier of the logical object being mutated
    header_name: Optional[str] = None


class Reconcile(Strict):
    read_step: str = Field(pattern=ID_RE)           # read-only step that can establish the external state
    committed_when: Condition                         # true => mutation is established as applied and correct
    absent_when: Condition                            # true => mutation is established as NOT applied
    adopt: dict[str, ValueSource] = Field(default_factory=dict)   # outputs to adopt from the read step if committed


# ---- browser actions ---------------------------------------------------------------------------------------------
class Locator(Strict):
    by: Literal["label", "role", "text"]
    name: str = Field(min_length=1, max_length=120)
    role: Optional[Literal["button", "textbox", "combobox", "link"]] = None
    exact: bool = True
    spec: Optional[TargetSpec] = None      # Phase 2: authorised target specification enabling bounded recovery; absent => Phase 1 behaviour (abstain)


class OpNavigate(Strict):
    op: Literal["navigate"]
    path: str = Field(pattern=r"^/[A-Za-z0-9_\-/]*$")


class OpLogin(Strict):
    op: Literal["login"]
    username_secret: str = Field(pattern=r"^[A-Z][A-Z0-9_]{0,40}$")
    password_secret: str = Field(pattern=r"^[A-Z][A-Z0-9_]{0,40}$")
    path: str = Field(default="/login", pattern=r"^/[A-Za-z0-9_\-/]*$")
    username_label: str = "Username"
    password_label: str = "Password"
    submit_name: str = "Sign in"
    success_path: str = Field(default="/customers", pattern=r"^/[A-Za-z0-9_\-/]*$")


class OpFill(Strict):
    op: Literal["fill"]
    target: Locator
    value: ValueSource


class OpSelect(Strict):
    op: Literal["select"]
    target: Locator
    value: ValueSource


class OpClick(Strict):
    op: Literal["click"]
    target: Locator
    commits: bool = False        # true => this click may commit a mutation (intent must exist, outcome may be uncertain)
    commit_path: str = Field(default="/register", pattern=r"^/[A-Za-z0-9_\-/]*$")


class OpWaitFor(Strict):
    op: Literal["wait_for"]
    kind: Literal["url_matches", "element_visible", "text_visible", "button_present"]
    pattern: str = Field(min_length=1, max_length=200)


class OpRead(Strict):
    op: Literal["read"]
    target: Locator
    store_as: str = Field(pattern=ID_RE)


class OpLookupCustomer(Strict):
    """Search + read-back of a customer record through the UI; classifies absent|match|conflict|ambiguous."""
    op: Literal["lookup_customer"]
    source_id: ValueSource
    email: ValueSource
    expected: dict[str, ValueSource]
    store_as: str = Field(pattern=ID_RE)


class OpObserveSubmitResult(Strict):
    """Classifies the page after a form submission: success|validation|transient|duplicate|unknown."""
    op: Literal["observe_submit_result"]
    store_as: str = Field(pattern=ID_RE)
    success_url_pattern: str = Field(default=r"/customers/\d+$", max_length=100)


class OpLookupRecord(Strict):
    """Search by business key and read ONE record (labelled fields + its line table). Zero or several matches are reported, never guessed.
    The record page stays open so a following click acts on that record only."""
    op: Literal["lookup_record"]
    search_path: str = Field(pattern=r"^/[A-Za-z0-9_\-/]*$")
    search_label: str = Field(min_length=1, max_length=80)
    key: ValueSource
    key_field: str = Field(pattern=ID_RE)
    fields: dict[str, str] = Field(min_length=1)          # output name -> label shown on the record page
    store_as: str = Field(pattern=ID_RE)


class OpLookupSupplier(Strict):
    """Search by supplier reference and tax number, read back identity, contact details and attached documents (by fingerprint).
    The record page stays open. `require` refuses to continue unless the observed record is in that state."""
    op: Literal["lookup_supplier"]
    supplier: ValueSource
    tax_id: ValueSource
    identity: dict[str, ValueSource]
    contact: dict[str, ValueSource]
    documents: ValueSource                       # verified manifest from a document.check step
    require: dict[Literal["status", "contact", "documents"], str] = Field(default_factory=dict)
    store_as: str = Field(pattern=ID_RE)


class OpUploadDocuments(Strict):
    """Attach the verified documents that the open supplier record does not hold yet. Bytes come from the source connection,
    stay in memory and are re-checked against the manifest before the first upload. Never a host file path."""
    op: Literal["upload_documents"]
    source: str = Field(pattern=ID_RE)
    supplier: ValueSource
    documents: ValueSource
    content_path: str = Field(pattern=r"^/[A-Za-z0-9_\-/{}]*$")
    max_bytes: int = Field(default=2_000_000, ge=1, le=5_000_000)


BrowserOp = Annotated[Union[OpNavigate, OpLogin, OpFill, OpSelect, OpClick, OpWaitFor, OpRead, OpLookupCustomer, OpLookupRecord, OpObserveSubmitResult, OpLookupSupplier, OpUploadDocuments], Field(discriminator="op")]


# ---- steps -------------------------------------------------------------------------------------------------------
class StepBase(Strict):
    id: str = Field(pattern=ID_RE)
    description: str = Field(default="", max_length=300)
    depends_on: list[str] = Field(default_factory=list)
    when: Optional[Condition] = None
    retry: RetryPolicy = Field(default_factory=RetryPolicy)
    timeout: TimeoutPolicy = Field(default_factory=TimeoutPolicy)
    mutation: Literal["read_only", "mutating"] = "read_only"
    idempotency: Idempotency = Field(default_factory=Idempotency)
    verification_step: Optional[str] = None      # required for mutating steps
    reconcile: Optional[Reconcile] = None        # required when a mutating step may be retried or its outcome can be uncertain
    approval_bind: list[str] = Field(default_factory=list)      # data any approval of this step must cover, whatever the policy says


class ApiRequestStep(StepBase):
    action: Literal["api.request"]
    connection: str = Field(pattern=ID_RE)
    method: Literal["GET", "PUT", "POST", "PATCH"]
    path: str = Field(pattern=r"^/[A-Za-z0-9_\-/{}]*$")          # {name} placeholders filled from path_params only
    path_params: dict[str, ValueSource] = Field(default_factory=dict)
    query: dict[str, ValueSource] = Field(default_factory=dict)
    json_body: dict[str, ValueSource] = Field(default_factory=dict)
    expect_status: list[int] = Field(default_factory=lambda: [200])
    response_fields: dict[str, Literal["string", "integer", "number", "boolean", "object", "array"]] = Field(default_factory=dict)
    output_map: dict[str, str] = Field(default_factory=dict)    # output name -> top-level response key ("*" = whole body)


class BrowserSessionStep(StepBase):
    action: Literal["browser.session"]
    connection: str = Field(pattern=ID_RE)
    actions: list[BrowserOp] = Field(min_length=1, max_length=40)


class DocumentCheckStep(StepBase):
    """Retrieve each listed document from the source connection and check type, size, signature and fingerprint. Stores no bytes."""
    action: Literal["document.check"]
    connection: str = Field(pattern=ID_RE)
    supplier: ValueSource
    manifest: ValueSource
    content_path: str = Field(pattern=r"^/[A-Za-z0-9_\-/{}]*$")        # {id} and {doc_id}
    allowed_types: list[str] = Field(min_length=1, max_length=10)
    required_types: list[str] = Field(default_factory=list, max_length=10)
    max_files: int = Field(default=10, ge=1, le=10)
    max_bytes: int = Field(default=2_000_000, ge=1, le=5_000_000)


class ValidateStep(StepBase):
    action: Literal["control.validate"]
    assertions: list[Condition] = Field(min_length=1)
    failure_message: str = "validation failed"


class ClaimIdentityStep(StepBase):
    """Reserve a real-world identity for this execution's business key; a second business key with the same identity stops."""
    action: Literal["control.claim_identity"]
    value: ValueSource
    scope: ValueSource


class BranchStep(StepBase):
    action: Literal["control.branch"]
    cases: list[tuple[str, Condition]] = Field(min_length=1)     # first true case wins; output.branch = label
    default: str = "default"


class StopStep(StepBase):
    action: Literal["control.stop"]
    outcome: Literal["succeeded", "failed"]
    category: str = "STOPPED"
    message: str = ""


class RequireReconciliationStep(StepBase):
    action: Literal["control.require_reconciliation"]
    reason: str = "explicit"


class VerifyStep(StepBase):
    """Checks conditions over observations (identity, field values, uniqueness, expected external identifier)."""
    action: Literal["verify.check"]
    checks: list[Condition] = Field(min_length=1)
    failure_message: str = "verification failed"
    output_map: dict[str, ValueSource] = Field(default_factory=dict)


class DataTransformStep(StepBase):
    """Pure typed transformations over earlier outputs; output = {name: result}."""
    action: Literal["data.transform"]
    transforms: dict[str, Transform] = Field(min_length=1)


Step = Annotated[Union[ApiRequestStep, BrowserSessionStep, DocumentCheckStep, ValidateStep, ClaimIdentityStep, BranchStep, StopStep, RequireReconciliationStep, VerifyStep, DataTransformStep], Field(discriminator="action")]


class FieldSpec(Strict):
    type: Literal["string", "integer", "number", "boolean"]
    required: bool = True
    pattern: Optional[str] = None
    min_length: Optional[int] = Field(default=None, ge=0)
    max_length: Optional[int] = Field(default=None, ge=1, le=10000)


QUEUE_TIMEOUT_S = 3600.0


class WorkflowDefinition(Strict):
    schema_version: Literal[1] = SCHEMA_VERSION
    workflow_id: str = Field(pattern=ID_RE)
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    business_key: ValueSource                                    # logical object serialized across executions
    input_schema: dict[str, FieldSpec] = Field(min_length=1)
    output_schema: dict[str, FieldSpec] = Field(default_factory=dict)
    steps: list[Step] = Field(min_length=1, max_length=60)
    outputs: dict[str, ValueSource] = Field(default_factory=dict)
    execution_timeout_s: float = Field(default=300, ge=5, le=3600)      # time being run, including retry backoff; queued time is not counted
    queue_timeout_s: float = Field(default=QUEUE_TIMEOUT_S, ge=5, le=86400)   # how old a request may be when a worker first takes it

    def canonical_json(self) -> str:
        data = self.model_dump(mode="json", by_alias=True, exclude_none=False)
        if data.get("queue_timeout_s") == QUEUE_TIMEOUT_S: data.pop("queue_timeout_s")     # added later: as below
        for s in data["steps"]:
            if not s.get("approval_bind"): s.pop("approval_bind", None)        # added later: earlier published versions keep their content hash
        return json.dumps(data, sort_keys=True, separators=(",", ":"))

    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode()).hexdigest()


def fingerprint(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def validate_input(schema: dict[str, FieldSpec], data: dict) -> list[str]:
    errs = []
    for k in data:
        if k not in schema: errs.append(f"unknown input field {k}")
    for k, spec in schema.items():
        if k not in data or data[k] is None:
            if spec.required: errs.append(f"missing required {k}")
            continue
        v = data[k]
        ok = {"string": isinstance(v, str), "integer": isinstance(v, int) and not isinstance(v, bool), "number": isinstance(v, (int, float)) and not isinstance(v, bool), "boolean": isinstance(v, bool)}[spec.type]
        if not ok: errs.append(f"{k}: expected {spec.type}"); continue
        if isinstance(v, str):
            if spec.pattern and not re.fullmatch(spec.pattern, v): errs.append(f"{k}: does not match pattern")
            if spec.min_length is not None and len(v) < spec.min_length: errs.append(f"{k}: too short")
            if spec.max_length is not None and len(v) > spec.max_length: errs.append(f"{k}: too long")
    return errs
