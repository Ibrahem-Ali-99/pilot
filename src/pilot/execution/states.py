from __future__ import annotations

from enum import StrEnum

from pilot.core.errors import IllegalTransition


class ExecState(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    RETRY_WAIT = "RETRY_WAIT"
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


TERMINAL = {ExecState.SUCCEEDED, ExecState.FAILED, ExecState.CANCELLED}
S = ExecState
TRANSITIONS: dict[ExecState, set[ExecState]] = {
    S.PENDING: {S.RUNNING, S.CANCELLED, S.FAILED},                         # FAILED: expired in the queue without ever running
    S.RUNNING: {S.RUNNING, S.RETRY_WAIT, S.AWAITING_APPROVAL, S.RECONCILIATION_REQUIRED, S.SUCCEEDED, S.FAILED, S.CANCELLED},   # RUNNING->RUNNING = lease takeover
    S.RETRY_WAIT: {S.RUNNING, S.CANCELLED, S.FAILED, S.RECONCILIATION_REQUIRED},
    S.AWAITING_APPROVAL: {S.RUNNING, S.CANCELLED, S.FAILED, S.RECONCILIATION_REQUIRED},
    S.RECONCILIATION_REQUIRED: {S.RUNNING, S.FAILED, S.CANCELLED},
    S.SUCCEEDED: set(), S.FAILED: set(), S.CANCELLED: set(),
}


def check_transition(a: str | ExecState, b: str | ExecState) -> None:
    a, b = ExecState(a), ExecState(b)
    if b not in TRANSITIONS[a]:
        raise IllegalTransition(f"{a} -> {b}")


class IntentState(StrEnum):
    PLANNED = "PLANNED"                    # recorded; mutation not yet attempted
    IN_FLIGHT = "IN_FLIGHT"                # about to be/being executed: outcome unknown if the owner dies
    NOT_EXECUTED = "NOT_EXECUTED"          # A: definitely did not execute
    COMMITTED_VERIFIED = "COMMITTED_VERIFIED"  # B: executed and independently verified
    UNCERTAIN = "UNCERTAIN"                # C: may have executed
    REJECTED = "REJECTED"                  # D: rejected by the external application


I = IntentState
INTENT_TRANSITIONS = {
    I.PLANNED: {I.IN_FLIGHT, I.NOT_EXECUTED},
    I.IN_FLIGHT: {I.COMMITTED_VERIFIED, I.NOT_EXECUTED, I.UNCERTAIN, I.REJECTED},
    I.UNCERTAIN: {I.COMMITTED_VERIFIED, I.NOT_EXECUTED, I.UNCERTAIN},          # via reconciliation only
    I.NOT_EXECUTED: {I.IN_FLIGHT},                                               # safe re-attempt after established absence
    I.REJECTED: {I.IN_FLIGHT},                                                   # re-attempt after rejection (policy permitting)
    I.COMMITTED_VERIFIED: set(),
}


def check_intent_transition(a: str, b: str) -> None:
    a, b = IntentState(a), IntentState(b)
    if b not in INTENT_TRANSITIONS[a]:
        raise IllegalTransition(f"intent {a} -> {b}")
