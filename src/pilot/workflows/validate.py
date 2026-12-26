"""Static validation of workflow definitions. Returns a list of issues; empty list == valid."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from pilot.workflows.conditions import refs_in
from pilot.workflows.models import (ApiRequestStep, BrowserSessionStep, DocumentCheckStep, Ref, WorkflowDefinition)


@dataclass(frozen=True)
class Issue:
    code: str
    message: str
    step: str | None = None

    def __str__(self):
        return f"[{self.code}]{'(' + self.step + ')' if self.step else ''} {self.message}"


class WorkflowInvalid(Exception):
    def __init__(self, issues: list[Issue]):
        super().__init__("; ".join(str(i) for i in issues)); self.issues = issues


def topo_order(defn: WorkflowDefinition) -> tuple[list[str], list[str]]:
    """Kahn's algorithm. Returns (order, cyclic_nodes)."""
    ids = [s.id for s in defn.steps]
    deps = {s.id: set(d for d in s.depends_on if d in ids) for s in defn.steps}
    order, ready = [], [i for i in ids if not deps[i]]
    remaining = {k: set(v) for k, v in deps.items()}
    while ready:
        n = ready.pop(0); order.append(n)
        for m in ids:
            if n in remaining[m]:
                remaining[m].discard(n)
                if not remaining[m] and m not in order and m not in ready: ready.append(m)
    return order, [i for i in ids if i not in order]


def ancestors(defn: WorkflowDefinition) -> dict[str, set[str]]:
    deps = {s.id: set(s.depends_on) for s in defn.steps}
    memo: dict[str, set[str]] = {}
    def go(n: str, seen: frozenset = frozenset()) -> set[str]:
        if n in memo: return memo[n]
        if n in seen: return set()
        out: set[str] = set()
        for d in deps.get(n, ()):
            if d in deps: out |= {d} | go(d, seen | {n})
        memo[n] = out
        return out
    return {n: go(n) for n in deps}


def validate_definition(defn: WorkflowDefinition, allowed_connections: Iterable[str]) -> list[Issue]:
    issues: list[Issue] = []
    allowed = set(allowed_connections)
    ids = [s.id for s in defn.steps]
    by_id = {s.id: s for s in defn.steps}
    if len(set(ids)) != len(ids):
        issues.append(Issue("DUPLICATE_STEP_ID", "step ids must be unique"))
    for s in defn.steps:
        for d in s.depends_on:
            if d not in by_id: issues.append(Issue("INVALID_DEPENDENCY", f"depends on unknown step {d}", s.id))
            if d == s.id: issues.append(Issue("INVALID_DEPENDENCY", "step depends on itself", s.id))
    _, cyc = topo_order(defn)
    if cyc: issues.append(Issue("CYCLE", f"dependency cycle among {cyc}"))
    anc = ancestors(defn) if not cyc else {}
    # bindings
    def check_ref(r: str, owner: str | None):
        parts = r.split(".")
        if parts[0] == "input":
            if len(parts) < 2 or parts[1] not in defn.input_schema:
                issues.append(Issue("INVALID_BINDING", f"unknown input field in {r}", owner))
        elif parts[0] == "steps":
            if len(parts) < 3 or parts[2] != "output" or parts[1] not in by_id:
                issues.append(Issue("INVALID_BINDING", f"bad step reference {r}", owner))
            elif owner is not None and anc and parts[1] not in anc.get(owner, set()):
                issues.append(Issue("INVALID_BINDING", f"{r} references a step that is not an ancestor of {owner}", owner))
    for r in refs_in(defn.business_key): check_ref(r, None)
    if isinstance(defn.business_key, Ref) is False and not refs_in(defn.business_key):
        issues.append(Issue("INVALID_BUSINESS_KEY", "business_key must reference an input field"))
    elif refs_in(defn.business_key) and not all(r.startswith("input.") for r in refs_in(defn.business_key)):
        issues.append(Issue("INVALID_BUSINESS_KEY", "business_key may only reference workflow input"))
    for s in defn.steps:
        body = s.model_copy(update={"reconcile": None})
        for r in [*refs_in(body), *s.approval_bind]:
            check_ref(r, s.id)
        if s.reconcile is not None:
            for r in refs_in(s.reconcile):
                parts = r.split(".")
                if parts[0] == "steps" and len(parts) > 1 and parts[1] == s.reconcile.read_step:
                    continue                      # the on-demand read step's own output
                check_ref(r, s.id)
    for name, src in defn.outputs.items():
        for r in refs_in(src): check_ref(r, None)
        if defn.output_schema and name not in defn.output_schema: issues.append(Issue("INVALID_BINDING", f"output {name} not in output_schema"))
    # connections
    for s in defn.steps:
        if not isinstance(s, (ApiRequestStep, BrowserSessionStep, DocumentCheckStep)): continue
        used = [s.connection, *(o.source for o in s.actions if o.op == "upload_documents")] if isinstance(s, BrowserSessionStep) else [s.connection]
        for name in used:
            if name not in allowed: issues.append(Issue("UNAUTHORIZED_CONNECTION", f"connection {name!r} is not registered for this tenant", s.id))
    # retry / mutation safeguards
    for s in defn.steps:
        if s.retry.backoff_max_s < s.retry.backoff_base_s:
            issues.append(Issue("INVALID_RETRY", "backoff_max_s < backoff_base_s", s.id))
        ops = s.actions if isinstance(s, BrowserSessionStep) else []
        commits = any(getattr(o, "commits", False) for o in ops)
        api_mut = isinstance(s, ApiRequestStep) and s.method != "GET"
        if any(o.op == "upload_documents" for o in ops): api_mut = True
        if (commits or api_mut) and s.mutation != "mutating":
            issues.append(Issue("MUTATION_MISCLASSIFIED", "step performs a consequential action but is not classified as mutating", s.id))
        if s.mutation == "mutating":
            if s.idempotency.strategy == "none":
                issues.append(Issue("MISSING_IDEMPOTENCY", "mutating step needs an idempotency strategy", s.id))
            if s.idempotency.business_key is None:
                issues.append(Issue("MISSING_BUSINESS_KEY", "mutating step needs idempotency.business_key", s.id))
            if s.idempotency.strategy == "header_key" and not s.idempotency.header_name:
                issues.append(Issue("MISSING_IDEMPOTENCY", "header_key strategy needs header_name", s.id))
            if not s.verification_step or s.verification_step not in by_id:
                issues.append(Issue("MISSING_VERIFICATION", "mutating step needs an existing verification_step", s.id))
            else:
                v = by_id[s.verification_step]
                if not (v.action in ("verify.check",) or v.mutation == "read_only"):
                    issues.append(Issue("MISSING_VERIFICATION", "verification_step must be a read-only/verify step", s.id))
                if anc and s.id not in anc.get(s.verification_step, set()):
                    issues.append(Issue("MISSING_VERIFICATION", "verification_step must (transitively) depend on the mutating step", s.id))
            if s.reconcile is None:
                issues.append(Issue("MISSING_RECONCILIATION", "mutating step needs a reconcile policy to handle uncertain outcomes", s.id))
            elif s.reconcile.read_step not in by_id or by_id[s.reconcile.read_step].mutation != "read_only":
                issues.append(Issue("MISSING_RECONCILIATION", "reconcile.read_step must be an existing read-only step", s.id))
            if commits and not any(getattr(o, "op", "") == "observe_submit_result" for o in ops):
                issues.append(Issue("MISSING_OUTCOME_OBSERVATION", "committing browser step must observe its submit result", s.id))
    return issues


def assert_valid(defn: WorkflowDefinition, allowed_connections: Iterable[str]) -> None:
    issues = validate_definition(defn, allowed_connections)
    if issues: raise WorkflowInvalid(issues)
