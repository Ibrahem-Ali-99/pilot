"""Whole-form recovery. Matches ALL authorised fields of a step to the candidates of ONE form as a constrained one-to-one assignment.

A pair is accepted only if the control carries the field's semantic identity (identity.py) AND the best assignment is unique (min-marginal regret >= REGRET_MIN).
Phase 2C removed "structural forcing" (accepting the last unmatched control for the last unmatched field): it executed wrong actions whenever an expected
field had been replaced by an unrelated control of the same type. Unmatched fields stay UNRESOLVED (abstain or operator mapping).
Consequential controls (submit / approve / delete) are never planned here."""
from __future__ import annotations

from dataclasses import dataclass, field

from .deterministic import actionable, role_compatible, score_candidate, weights_for
from .identity import is_identity
from .models import Consequence, ElementCandidate, PageObservation, TargetSpec

LEX_MIN = 0.5
REGRET_MIN = 0.08          # best assignment must beat the best assignment that excludes this pair by at least this much total score
DUMMY = 0.25               # score of leaving a field unassigned
FORM_MARGIN = 0.08         # best form must beat the runner-up form by this much (mean score) else the form is ambiguous
IDENTITY_BONUS = 1.0
INF = 1e6


def kind_of(c: ElementCandidate) -> str:
    if c.role in ("combobox", "listbox"): return "select"
    if c.tag == "textarea": return "textarea"
    return c.input_type or "text"


def spec_kinds(spec: TargetSpec) -> set[str]:
    """Control kinds a spec admits. An undeclared textbox admits any text-like kind; a declared type is a hard constraint."""
    if spec.action == "select": return {"select"}
    t = (spec.input_type or "").lower()
    if t in ("", "text"): return {"text", "textarea", "search"}
    return {t}


def is_plannable(spec: TargetSpec) -> bool:
    return spec.action in ("fill", "select") and spec.consequence != Consequence.CONSEQUENTIAL


@dataclass
class Pair:
    spec_idx: int
    cid: str
    score: float
    sources: list[str]
    regret: float


@dataclass
class FormPlan:
    ok: bool = False
    reason: str = ""
    form: int | None = None
    pairs: dict[int, Pair] = field(default_factory=dict)         # spec index -> accepted pair
    unresolved: dict[int, str] = field(default_factory=dict)     # spec index -> why
    taken: set[str] = field(default_factory=set)                 # cids claimed by accepted pairs

    def cid_for(self, i: int) -> str | None:
        p = self.pairs.get(i); return p.cid if p else None


def _hungarian(cost: list[list[float]]) -> tuple[float, list[int]]:
    """Min-cost assignment of n rows to m>=n columns (e-maxx potentials). Returns (total, col per row)."""
    n, m = len(cost), len(cost[0]); u = [0.0] * (n + 1); v = [0.0] * (m + 1); p = [0] * (m + 1); way = [0] * (m + 1)
    for i in range(1, n + 1):
        p[0] = i; j0 = 0; minv = [float("inf")] * (m + 1); used = [False] * (m + 1)
        while True:
            used[j0] = True; i0 = p[j0]; delta = float("inf"); j1 = 0
            for j in range(1, m + 1):
                if not used[j]:
                    cur = cost[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]: minv[j] = cur; way[j] = j0
                    if minv[j] < delta: delta = minv[j]; j1 = j
            for j in range(m + 1):
                if used[j]: u[p[j]] += delta; v[j] -= delta
                else: minv[j] -= delta
            j0 = j1
            if p[j0] == 0: break
        while True:
            j1 = way[j0]; p[j0] = p[j1]; j0 = j1
            if j0 == 0: break
    ans = [-1] * n
    for j in range(1, m + 1):
        if p[j]: ans[p[j] - 1] = j - 1
    return sum(cost[i][ans[i]] for i in range(n)), ans


def _solve(S: list[list[float | None]], forbid: tuple[int, int] | None = None) -> tuple[float, list[int]]:
    n, m = len(S), len(S[0]) if S else 0
    cost = [[-(v if (v := S[i][j]) is not None else -INF) for j in range(m)] + [-DUMMY if k == i else -DUMMY for k in range(n)] for i in range(n)]
    for i in range(n):
        for j in range(m):
            if S[i][j] is None or (forbid is not None and forbid == (i, j)): cost[i][j] = INF
    return _hungarian(cost)


def plan_form(specs: list[TargetSpec], obs: PageObservation, lex_evidence, identity=is_identity) -> FormPlan:
    """specs: ALL recoverable field specs of the step (non-plannable ones are ignored and reported unresolved). lex_evidence(spec, cand, weights) -> float."""
    idx = [i for i, s in enumerate(specs) if is_plannable(s)]
    if len(idx) < 2: return FormPlan(reason="fewer than two plannable fields")
    ps = [specs[i] for i in idx]; W = [weights_for(s, obs) for s in ps]
    forms = sorted({c.form for c in obs.candidates})
    plans = []
    for f in forms:
        cands = [c for c in obs.candidates if c.form == f]; m = len(cands)
        compat = lambda s, c: role_compatible(s, c) and actionable(s, c, obs) and kind_of(c) in spec_kinds(s)
        S = [[(score_candidate(s, c, W[a]).score + (IDENTITY_BONUS if identity(s, c, obs) else 0.0) if compat(s, c) else None) for c in cands] for a, s in enumerate(ps)]
        if all(all(x is None for x in row) for row in S): continue
        tot, ans = _solve(S)
        assign = {a: ans[a] for a in range(len(ps)) if ans[a] < m}
        regret = {}
        for a, j in assign.items():
            alt, _ = _solve(S, forbid=(a, j)); regret[a] = round(alt - tot, 4)      # _solve returns MIN cost (= -score): regret = cost without the pair - best cost >= 0
        accepted: dict[int, Pair] = {}; why: dict[int, str] = {}
        for a in range(len(ps)):
            si, k = idx[a], assign.get(a)
            score = None if k is None else S[a][k]
            if k is None or score is None: why[si] = "unassigned"
            elif not (identity(ps[a], cands[k], obs) and lex_evidence(ps[a], cands[k], W[a]) >= LEX_MIN): why[si] = "assigned control does not carry this field's identity"
            elif regret[a] < REGRET_MIN: why[si] = "several equally good assignments"
            else: accepted[si] = Pair(si, cands[k].cid, score, ["identity"], regret[a])
        fscore = sum(S[a][j] or 0.0 for a, j in assign.items()) / len(ps)      # _solve never assigns an incompatible pair
        plans.append((f, fscore, accepted, why))
    if not plans: return FormPlan(reason="no form with compatible controls")
    plans.sort(key=lambda x: (-len(x[2]), -x[1]))
    best = plans[0]
    if len(plans) > 1 and len(plans[1][2]) >= len(best[2]) and best[1] - plans[1][1] < FORM_MARGIN and len(best[2]) > 0: return FormPlan(reason=f"ambiguous form (scores {best[1]:.2f} vs {plans[1][1]:.2f})")
    f, _, accepted, why = best
    return FormPlan(ok=bool(accepted), reason="" if accepted else "no accepted pairs", form=f, pairs=accepted, unresolved=why, taken={p.cid for p in accepted.values()})
