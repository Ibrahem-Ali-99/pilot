"""Restricted, typed evaluation of bindings and conditions. No eval/exec; paths are dotted keys / list indexes only."""
from __future__ import annotations

from typing import Any

from pilot.workflows.models import AllOf, AnyOf, Cmp, Condition, Lit, NotOf, Ref, ValueSource


class BindingError(Exception):
    pass


_MISSING = object()


def _walk(obj: Any, parts: list[str]) -> Any:
    for p in parts:
        if isinstance(obj, dict):
            if p not in obj: return _MISSING
            obj = obj[p]
        elif isinstance(obj, list) and p.isdigit():
            i = int(p)
            if i >= len(obj): return _MISSING
            obj = obj[i]
        else:
            return _MISSING
    return obj


def resolve(src: ValueSource, ctx: dict, *, strict: bool = True) -> Any:
    """ctx = {"input": {...}, "steps": {step_id: {"output": {...}}}}"""
    if isinstance(src, Lit):
        return src.literal
    v = _walk(ctx, src.ref.split("."))
    if v is _MISSING:
        if strict: raise BindingError(f"unresolvable reference {src.ref}")
        return None
    return v


def exists(src: ValueSource, ctx: dict) -> bool:
    if isinstance(src, Lit): return src.literal is not None
    v = _walk(ctx, src.ref.split("."))
    return v is not _MISSING and v is not None


def evaluate(cond: Condition, ctx: dict) -> bool:
    if isinstance(cond, AllOf): return all(evaluate(c, ctx) for c in cond.all)
    if isinstance(cond, AnyOf): return any(evaluate(c, ctx) for c in cond.any)
    if isinstance(cond, NotOf): return not evaluate(cond.not_, ctx)
    assert isinstance(cond, Cmp)
    if cond.op == "exists": return exists(cond.left, ctx)
    if cond.op == "not_exists": return not exists(cond.left, ctx)
    left = resolve(cond.left, ctx)
    if cond.right is None: raise BindingError(f"op {cond.op} needs right operand")
    right = resolve(cond.right, ctx)
    if cond.op == "eq": return left == right
    if cond.op == "ne": return left != right
    if cond.op == "in": return left in right
    if cond.op == "not_in": return left not in right
    if cond.op in ("gt", "ge", "lt", "le"):
        try:
            return {"gt": left > right, "ge": left >= right, "lt": left < right, "le": left <= right}[cond.op]
        except TypeError as e:
            raise BindingError(str(e)) from e
    if cond.op == "matches":
        if not isinstance(right, str) or len(right) > 200 or not isinstance(left, str): return False
        import re
        return re.fullmatch(right, left) is not None
    if cond.op == "fields_match":
        if not isinstance(left, dict) or not isinstance(right, dict) or not cond.keys: raise BindingError("fields_match needs two mappings and keys")
        return all(str(left.get(k, "")).strip() == str(right.get(k, "")).strip() for k in cond.keys)
    raise BindingError(f"unsupported op {cond.op}")


def refs_in(obj: Any) -> list[str]:
    """All Ref strings inside a model/dict tree (for static validation)."""
    out: list[str] = []
    def go(x):
        if isinstance(x, Ref): out.append(x.ref)
        elif hasattr(type(x), "model_fields"):
            for k in type(x).model_fields: go(getattr(x, k))
        elif isinstance(x, dict):
            for v in x.values(): go(v)
        elif isinstance(x, (list, tuple)):
            for v in x: go(v)
    go(obj)
    return out
