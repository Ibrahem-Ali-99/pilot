"""Search persisted tables for secret values. No imports of the stack, so the detector itself is unit-testable.
A query that cannot be answered raises: it never counts as clean. Errors name the table, never the value."""
from __future__ import annotations

from collections.abc import Callable

IDENTIFIER_KEYS = ("_USER",)          # account names: labelled for review, but a match still FAILS the scan like any other


def find_leaks(needles: dict[str, str], tables: list[str], query: Callable[[str], str]) -> list[tuple[str, str, str]]:
    """Every (secret name, table, row count) where a value occurs. One query per table counts every value separately."""
    if not needles: raise RuntimeError("security scan has no values to look for")
    literals = [v.replace("'", "''") for v in needles.values()]
    counts: dict[str, list[str]] = {}
    for t in tables:
        columns = ", ".join(f"count(*) filter (where position('{lit}' in t) > 0)" for lit in literals)
        answer = query(f"select {columns} from (select x::text as t from {t} x) s").split("|")
        if len(answer) != len(literals) or not all(n.isdigit() for n in answer): raise RuntimeError(f"security query on {t} returned no count")
        counts[t] = answer
    return [(k, t, counts[t][i]) for i, k in enumerate(needles) for t in tables if int(counts[t][i])]


def kind_of(key: str) -> str:
    return "identifier" if key.endswith(IDENTIFIER_KEYS) else "secret"
