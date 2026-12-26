"""Typed, deterministic data transformations for workflow steps. No expressions, no code: each operation is a fixed function.
Missing, malformed or incompatible values raise TransformError; nothing is silently coerced or defaulted."""
from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field

from pilot.workflows.sources import Lit, Ref, ValueSource


class TransformError(Exception):
    pass


class _Op(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Select(_Op):
    op: Literal["select"]
    source: ValueSource
    fields: list[str] = Field(min_length=1, max_length=40)


class Rename(_Op):
    op: Literal["rename"]
    source: ValueSource
    mapping: dict[str, str] = Field(min_length=1)


class Normalize(_Op):
    op: Literal["normalize"]
    source: ValueSource
    steps: list[Literal["trim", "upper", "lower", "collapse_ws"]] = Field(min_length=1)


class Date(_Op):
    op: Literal["date"]
    source: ValueSource
    formats: list[str] = Field(min_length=1, max_length=5)          # accepted input formats; output is ISO YYYY-MM-DD


class ToInteger(_Op):
    op: Literal["to_integer"]
    source: ValueSource


class ToDecimal(_Op):
    op: Literal["to_decimal"]
    source: ValueSource


class BuildObject(_Op):
    op: Literal["object"]
    fields: dict[str, ValueSource] = Field(min_length=1)


class CompareQuantities(_Op):
    """Order lines vs fulfilled lines ([{sku, qty}]) -> full | partial | none | conflict (unknown SKU or over-fulfilment)."""
    op: Literal["compare_quantities"]
    ordered: ValueSource
    fulfilled: ValueSource


Transform = Annotated[Union[Select, Rename, Normalize, Date, ToInteger, ToDecimal, BuildObject, CompareQuantities], Field(discriminator="op")]


def _get(src: ValueSource, ctx: dict) -> Any:
    if isinstance(src, Lit): return src.literal
    cur: Any = ctx
    for part in src.ref.split("."):
        if isinstance(cur, dict) and part in cur: cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur): cur = cur[int(part)]
        else: raise TransformError(f"missing value {src.ref}")
    return cur


def _mapping(src: ValueSource, ctx: dict) -> dict:
    v = _get(src, ctx)
    if not isinstance(v, dict): raise TransformError("expected an object")
    return v


def _select(t: Select, ctx: dict) -> dict:
    o = _mapping(t.source, ctx); gone = [f for f in t.fields if f not in o]
    if gone: raise TransformError(f"missing fields {gone}")
    return {f: o[f] for f in t.fields}


def _rename(t: Rename, ctx: dict) -> dict:
    o = _mapping(t.source, ctx); gone = [f for f in t.mapping if f not in o]
    if gone: raise TransformError(f"missing fields {gone}")
    out = {t.mapping.get(k, k): v for k, v in o.items()}
    if len(out) != len(o): raise TransformError("rename would overwrite a field")
    return out


def _normalize(t: Normalize, ctx: dict) -> str:
    v = _get(t.source, ctx)
    if not isinstance(v, str): raise TransformError("normalize needs a string")
    fns: dict[str, Callable[[str], str]] = {"trim": str.strip, "upper": str.upper, "lower": str.lower, "collapse_ws": lambda s: re.sub(r"\s+", " ", s)}
    for name in t.steps: v = fns[name](v)
    return v


def _date(t: Date, ctx: dict) -> str:
    v = _get(t.source, ctx)
    if isinstance(v, str):
        for fmt in t.formats:
            try: return datetime.strptime(v, fmt).date().isoformat()
            except ValueError: continue
    raise TransformError("value is not a date in an accepted format")


def _integer(t: ToInteger, ctx: dict) -> int:
    v = _get(t.source, ctx)
    if isinstance(v, int) and not isinstance(v, bool): return v
    if isinstance(v, str) and re.fullmatch(r"\s*-?\d{1,18}\s*", v): return int(v)
    raise TransformError("value is not an integer")


def _decimal(t: ToDecimal, ctx: dict) -> str:
    v = _get(t.source, ctx)
    if isinstance(v, (str, int)) and not isinstance(v, bool):
        try:
            d = Decimal(str(v).strip())
            if d.is_finite(): return str(d)
        except InvalidOperation: pass
    raise TransformError("value is not a decimal number")


def _object(t: BuildObject, ctx: dict) -> dict:
    return {k: _get(v, ctx) for k, v in t.fields.items()}


def _totals(v: Any) -> dict[str, int]:
    if not isinstance(v, list): raise TransformError("lines must be a list")
    out: dict[str, int] = {}
    for line in v:
        sku, qty = (line.get("sku"), line.get("qty")) if isinstance(line, dict) else (None, None)
        if not isinstance(sku, str) or not sku or not isinstance(qty, int) or isinstance(qty, bool) or qty < 0: raise TransformError("malformed line")
        out[sku] = out.get(sku, 0) + qty
    return out


def _compare(t: CompareQuantities, ctx: dict) -> dict:
    want, got = _totals(_get(t.ordered, ctx)), _totals(_get(t.fulfilled, ctx))
    if not want or not sum(want.values()): raise TransformError("order has no quantities")
    problems = [f"unknown sku {s}" for s in sorted(got) if s not in want] + [f"over-fulfilled {s}" for s in sorted(want) if got.get(s, 0) > want[s]]
    if problems: outcome = "conflict"
    elif not sum(got.values()): outcome = "none"
    elif all(got.get(s, 0) == q for s, q in want.items()): outcome = "full"
    else: outcome = "partial"
    return {"outcome": outcome, "ordered_units": sum(want.values()), "fulfilled_units": sum(got.values()),
            "lines": [{"sku": s, "ordered": want.get(s, 0), "fulfilled": got.get(s, 0)} for s in sorted(set(want) | set(got))], "problems": problems}


_APPLY: dict[type, Callable[..., Any]] = {Select: _select, Rename: _rename, Normalize: _normalize, Date: _date, ToInteger: _integer, ToDecimal: _decimal, BuildObject: _object, CompareQuantities: _compare}


def apply(t: Transform, ctx: dict) -> Any:
    return _APPLY[type(t)](t, ctx)


__all__ = ["Transform", "TransformError", "apply", "Ref", "Lit"]
