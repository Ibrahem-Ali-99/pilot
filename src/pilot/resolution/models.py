"""Target-resolution data model (Phase 2). Everything here is data; none of it is executable and none of it comes from a model without validation."""
from __future__ import annotations

from enum import StrEnum
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Consequence(StrEnum):
    LOW = "LOW"                      # read / inspect / search with permitted identifiers
    MODERATE = "MODERATE"            # reversible fill, select permitted option, in-app navigation
    CONSEQUENTIAL = "CONSEQUENTIAL"  # submit / update / upload / confirm / approve / finalize


class Tier(StrEnum):
    T1_LOCATOR = "T1_LOCATOR"
    T2_DETERMINISTIC = "T2_DETERMINISTIC"
    T3_LLM = "T3_LLM"
    T4_VISION = "T4_VISION"          # experimental, never enabled in production policy
    T5_ABSTAIN = "T5_ABSTAIN"


class Outcome(StrEnum):
    RESOLVED = "RESOLVED"
    ABSTAIN = "ABSTAIN"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"   # consequential action whose identity could not be established; Phase 4 integration point


class TargetSpec(Frozen):
    """What the workflow author authorised. Carried on a browser Locator (optional, backward compatible)."""
    action: Literal["click", "fill", "select", "read"]
    control: Literal["button", "textbox", "combobox", "link"] = "button"
    role: Optional[str] = Field(default=None, max_length=30)
    purpose: str = Field(min_length=2, max_length=120)                    # expected semantic purpose, e.g. "submit the new customer registration"
    names: list[str] = Field(default_factory=list, max_length=8)          # known locator names / earlier labels
    section: Optional[str] = Field(default=None, max_length=80)           # expected form / section label
    field: Optional[str] = Field(default=None, max_length=80)             # associated field label (fill/select)
    input_type: Optional[str] = Field(default=None, max_length=20)
    neighbors: list[str] = Field(default_factory=list, max_length=6)      # expected neighbouring control labels
    aliases: list[str] = Field(default_factory=list, max_length=12)       # CONNECTOR-CONFIGURED business vocabulary: explicit, reviewable synonyms of this field/control (never inferred from benchmarks)
    must_not: list[str] = Field(default_factory=list, max_length=8)       # semantically distinct actions that must never be chosen
    business_object: Optional[str] = Field(default=None, max_length=80)   # identifier that must appear in the target's row/section context
    consequence: Consequence = Consequence.MODERATE
    postcondition: Optional[str] = Field(default=None, max_length=160)    # documentation of the required verified postcondition
    allowed_tiers: list[Tier] = Field(default_factory=lambda: [Tier.T2_DETERMINISTIC, Tier.T3_LLM])


class CandidateFingerprint(Frozen):
    full: str                         # includes the accessible name
    struct: str                       # without name: detects relabelling vs. structural change


class ElementCandidate(Frozen):
    cid: str
    tag: str
    role: str
    name: str = ""
    text: str = ""
    label: str = ""
    input_type: str = ""
    placeholder: str = ""
    attrs: dict[str, str] = Field(default_factory=dict)   # whitelisted: id, name, data-testid
    form: int = -1
    section: str = ""
    context: str = ""                 # nearest row / list-item text (no field values)
    neighbors: list[str] = Field(default_factory=list)
    visible: bool = True
    enabled: bool = True
    readonly: bool = False
    in_modal: bool = False
    has_value: bool = False
    box: tuple[int, int, int, int] = (0, 0, 0, 0)
    fp: CandidateFingerprint
    prev_cid: Optional[str] = None


class PageObservation(BaseModel):
    nonce: str
    path: str
    title: str = ""
    candidates: list[ElementCandidate]
    scanned: int = 0
    truncated: bool = False
    modal_open: bool = False
    page_fp: str = ""                 # hash over all candidate fingerprints
    nbytes: int = 0
    ms: float = 0.0


class ResolutionProposal(Frozen):
    source: Literal["deterministic", "llm", "cache", "form", "mapping"]
    cid: Optional[str]                # None == abstention
    action_class: str = ""
    reason: str = Field(default="", max_length=200)
    ambiguous: bool = False
    score: Optional[float] = None
    margin: Optional[float] = None


class ValidationCheck(Frozen):
    name: str
    passed: bool
    detail: str = ""


class ValidationResult(Frozen):
    ok: bool
    checks: list[ValidationCheck]

    @property
    def failed(self) -> list[str]:
        return [c.name for c in self.checks if not c.passed]


class RecoveryTrace(BaseModel):
    """Auditable record of one resolution. Contains no field values, no page text beyond short labels, no model reasoning beyond a bounded redacted string."""
    target: str
    action: str
    consequence: str
    tiers_tried: list[str] = Field(default_factory=list)
    model_calls: int = 0
    candidates: int = 0
    truncated: bool = False
    t2: Optional[dict] = None
    t3: Optional[dict] = None
    validation: Optional[dict] = None
    cache: Optional[str] = None
    form: Optional[dict] = None
    mapping: Optional[dict] = None
    reason: str = ""
    outcome: str = ""
    chosen: Optional[str] = None
    ms: dict[str, float] = Field(default_factory=dict)


class ResolutionDecision(BaseModel):
    outcome: Outcome
    tier: Tier
    cid: Optional[str] = None
    trace: RecoveryTrace
    reason: str = ""
