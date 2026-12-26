"""Recovery policy: risk-specific thresholds and tier permissions. Thresholds are evidence cut-offs tuned on the calibration split; they are not probabilities."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .models import Consequence, Tier


@dataclass(frozen=True)
class Thresholds:
    accept_score: float
    accept_margin: float
    shortlist_floor: float = 0.25
    competitor_delta: float = 0.10


@dataclass(frozen=True)
class RecoveryPolicy:
    mode: str = "off"                          # off | deterministic | hybrid
    version: str = "2c.1"                      # scopes cached mappings: a policy / threshold / validator change invalidates every cached descriptor
    thresholds: dict = field(default_factory=lambda: {
        Consequence.LOW: Thresholds(0.40, 0.08),
        Consequence.MODERATE: Thresholds(0.45, 0.10),
        Consequence.CONSEQUENTIAL: Thresholds(0.45, 0.20, competitor_delta=0.15),
    })
    shortlist_k: int = 8
    max_model_calls_per_target: int = 1
    form_recovery: bool = False                # Phase 2B: whole-form constrained assignment for fill/select targets (consequential controls are never planned)
    semantic_identity: bool = True             # Phase 2C: a field needs its own semantic identity or an approved mapping. Not settable from the environment (ablation only).
    validate_t1: bool = False                  # also run the independent validator on T1 (exact-locator) hits; zero model calls
    stability_wait_s: float = 1.5              # bounded wait for delayed / dynamic rendering before concluding the target is missing
    llm_allowed: dict = field(default_factory=lambda: {Consequence.LOW: True, Consequence.MODERATE: True, Consequence.CONSEQUENTIAL: True})

    def tier_allowed(self, tier: Tier, consequence: Consequence) -> bool:
        if self.mode == "off": return False
        if tier == Tier.T2_DETERMINISTIC: return True
        if tier == Tier.T3_LLM: return self.mode == "hybrid" and self.llm_allowed.get(consequence, False)
        return False                            # T4 vision: experimental only, never production

    @staticmethod
    def from_env() -> "RecoveryPolicy":
        return RecoveryPolicy(mode=os.environ.get("PILOT_RECOVERY", "off"), validate_t1=os.environ.get("PILOT_VALIDATE_T1", "0") == "1", form_recovery=os.environ.get("PILOT_FORM_RECOVERY", "0") == "1")


@dataclass
class RecoveryContext:
    """Per-step execution facts the validator needs. `lease_ok` re-checks lease ownership immediately before an action."""
    tenant: str = ""
    connection: str = ""
    workflow_version: str = ""
    step_id: str = ""
    mutating_step: bool = False
    intent_open: bool = False                  # an operation intent has been committed IN_FLIGHT for this step (Phase 1 safeguard)
    lease_ok: Optional[Callable[[], bool]] = None
    policy: RecoveryPolicy = field(default_factory=RecoveryPolicy)
    proposer: Any = None                    # LLMProposer | None
    cache: Any = None                       # RecoveryCache | None
    traces: list = field(default_factory=list)
    op_index: int = 0
    mappings: Optional[Callable] = None        # async () -> list[ApprovedMapping] for this tenant / connection / workflow version / step (operator-approved only)
    request_sink: Optional[Callable] = None    # async (items) -> None: records what an operator must decide after an abstention
    siblings: list = field(default_factory=list)   # TargetSpecs of the other recoverable targets in the same browser step (one-to-one assignment evidence)
