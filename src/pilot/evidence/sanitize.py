from __future__ import annotations

import re
from typing import Any

from pilot.core.errors import ErrorCategory as EC, PilotError

SENSITIVE_KEYS = re.compile(r"(pass(word)?|secret|token|cookie|authorization|auth|api[_-]?key|session|sid|bearer)", re.I)
BEARER = re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]+")
# For data that must arrive unaltered, only what is shaped like a credential counts: "Torch Bearer Foundation" is a company name.
SECRET_KEYS = re.compile(r"(?i)(^|[_\-. ])(pass(word)?|secret|token|cookie|authorization|auth|api[_\-]?key|session|sid|bearer)($|[_\-. ])")
TOKEN = re.compile(r"(?i)bearer\s+(?=[A-Za-z._\-]*[0-9._])[A-Za-z0-9._\-]{7,}")
MAX_STR, MAX_ITEMS, MAX_DEPTH = 200, 40, 5
DATA_STR, DATA_ITEMS, DATA_DEPTH = 4000, 500, 8        # bounds on data carried between steps


def sanitize(obj: Any, depth: int = 0, *, max_str: int = MAX_STR, max_items: int = MAX_ITEMS, max_depth: int = MAX_DEPTH,
             keys: re.Pattern[str] = SENSITIVE_KEYS, values: re.Pattern[str] = BEARER) -> Any:
    """Whitelist-style safety net for evidence: redacts sensitive keys/values, truncates, bounds depth.
    The result is for people to read. It is never the input of a later step: see `carry`."""
    if depth > max_depth: return "<truncated>"
    def inner(v: Any) -> Any: return sanitize(v, depth + 1, max_str=max_str, max_items=max_items, max_depth=max_depth, keys=keys, values=values)
    if isinstance(obj, dict):
        return {str(k)[:60]: ("<redacted>" if keys.search(str(k)) else inner(v)) for k, v in list(obj.items())[:max_items]}
    if isinstance(obj, (list, tuple)): return [inner(v) for v in list(obj)[:max_items]]
    if isinstance(obj, str): return values.sub("Bearer <redacted>", obj)[:max_str]
    if isinstance(obj, (int, float, bool)) or obj is None: return obj
    return str(obj)[:max_str]


def _where(obj: Any, kept: Any) -> str:
    """Path of the first difference, by field name only; the value itself is never reported."""
    if isinstance(obj, dict) and isinstance(kept, dict):
        for k, v in obj.items():
            if str(k)[:60] not in kept or kept[str(k)[:60]] != v: return ".".join(x for x in (str(k)[:60], _where(v, kept.get(str(k)[:60]))) if x)
    if isinstance(obj, (list, tuple)) and isinstance(kept, list):
        for i, v in enumerate(obj):
            if i >= len(kept) or kept[i] != v: return ".".join(x for x in (str(i), _where(v, kept[i] if i < len(kept) else None)) if x)
    return ""


def faithful(obj: Any) -> Any:
    """`obj` bounded for passing on or for review; equal to `obj` unless something had to be cut or withheld."""
    return sanitize(obj, max_str=DATA_STR, max_items=DATA_ITEMS, max_depth=DATA_DEPTH, keys=SECRET_KEYS, values=TOKEN)


def carry(obj: Any, *, mutation_possible: bool = False) -> Any:
    """A step's output as later steps (and a restarted worker) will use it: exactly as produced, or not at all. Anything that evidence rules
    would cut or redact stops the step, because writing an altered value and verifying it against the same altered copy reads as success."""
    kept = faithful(obj)
    if kept != obj:
        raise PilotError(EC.VALIDATION, f"the value at {_where(obj, kept) or 'the top level'} is too large, or looks like a credential, to be carried without altering it",
                         mutation_possible=mutation_possible)
    return kept
