from __future__ import annotations

from enum import StrEnum


class ErrorCategory(StrEnum):
    NETWORK = "NETWORK"                    # DNS/connect failure: request provably not sent or not processed
    TIMEOUT = "TIMEOUT"                    # outcome unknown if request may have been sent
    AUTHENTICATION = "AUTHENTICATION"
    AUTHORIZATION = "AUTHORIZATION"
    RATE_LIMITED = "RATE_LIMITED"
    INVALID_RESPONSE = "INVALID_RESPONSE"
    REJECTED = "REJECTED"                  # application rejected the mutation (definitely not applied)
    UNCERTAIN_OUTCOME = "UNCERTAIN_OUTCOME"  # mutation may have been applied
    QUEUE_EXPIRED = "QUEUE_EXPIRED"        # never started: waited in the queue past its limit; nothing was read or written
    VALIDATION = "VALIDATION"              # input/data validation failed (non retryable)
    CONFLICT = "CONFLICT"                  # conflicting external state
    TARGET_NOT_RESOLVED = "TARGET_NOT_RESOLVED"
    BROWSER_CRASH = "BROWSER_CRASH"
    POLICY_BLOCKED = "POLICY_BLOCKED"
    TRANSIENT = "TRANSIENT"                # transient failure before any mutation
    INTERNAL = "INTERNAL"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"  # paused for a human decision; nothing was sent
    APPROVAL_INVALID = "APPROVAL_INVALID"    # expired, revoked, mismatched or already used


RETRYABLE_DEFAULT = {ErrorCategory.NETWORK, ErrorCategory.TRANSIENT, ErrorCategory.RATE_LIMITED, ErrorCategory.BROWSER_CRASH}


class PilotError(Exception):
    def __init__(self, category: ErrorCategory, message: str = "", *, mutation_possible: bool = False, details: dict | None = None):
        super().__init__(f"{category}: {message}")
        self.category, self.message, self.mutation_possible, self.details = category, message, mutation_possible, details or {}


class StaleLeaseError(Exception):
    """The worker no longer owns the execution (lease expired / fencing token superseded)."""


class IllegalTransition(Exception):
    pass


class CancelledByRequest(Exception):
    pass


class StopRequested(Exception):
    def __init__(self, outcome: str, category: str, message: str):
        super().__init__(message); self.outcome, self.category, self.message = outcome, category, message


class ReconciliationRequired(Exception):
    def __init__(self, reason: str, details: dict | None = None):
        super().__init__(reason); self.reason, self.details = reason, details or {}
