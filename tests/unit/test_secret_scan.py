"""The secret scan itself: a planted value is found, an unanswered query can never read as clean, and identifiers are not silently excused."""
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "benchmarks" / "phase1"))
from leakscan import find_leaks, kind_of  # noqa: E402

SECRET = "zz-SYNTH-SECRET-4b1d9e'quote"


def table(rows: dict):
    """Stands in for psql: answers the one-query-per-table count from in-memory rows."""
    def query(sql: str) -> str:
        literals = [part.rsplit("' in t)", 1)[0].replace("''", "'") for part in sql.split("position('")[1:]]
        name = sql.split("x::text as t from ", 1)[1].split(" x)", 1)[0]
        return "|".join(str(sum(lit in row for row in rows.get(name, []))) for lit in literals)
    return query


def test_planted_secret_is_detected_with_its_table_and_count():
    q = table({"evidence": ["ok", f"leaked {SECRET} here"], "executions": ["nothing"]})
    assert find_leaks({"SECRET_X": SECRET}, ["evidence", "executions"], q) == [("SECRET_X", "evidence", "1")]


def test_clean_tables_report_nothing():
    assert find_leaks({"SECRET_X": SECRET}, ["evidence"], table({"evidence": ["a", "b"]})) == []


@pytest.mark.parametrize("answer", ["", "ERROR:  relation does not exist"])
def test_unanswered_query_never_counts_as_clean(answer):
    with pytest.raises(RuntimeError):
        find_leaks({"SECRET_X": SECRET}, ["evidence"], lambda sql: answer)


def test_failing_query_error_does_not_echo_the_secret():
    with pytest.raises(RuntimeError) as e:
        find_leaks({"SECRET_X": SECRET}, ["evidence"], lambda sql: "")
    assert "SYNTH" not in str(e.value)


def test_identifier_matches_are_still_reported_as_leaks():
    q = table({"evidence": ["portal-9a8b7c logged in"]})
    assert find_leaks({"SECRET_PORTAL_USER": "portal-9a8b7c"}, ["evidence"], q) and kind_of("SECRET_PORTAL_USER") == "identifier"
    assert kind_of("SECRET_PORTAL_PASSWORD") == kind_of("SECRET_CRM_TOKEN") == "secret"


def test_each_table_is_asked_once_and_every_value_is_still_looked_for():
    asked = []
    def query(sql: str) -> str:
        asked.append(sql)
        return "0|2|0"
    assert find_leaks({"A": "aaaaaaaa", "B": "bbbbbbbb", "C": "cccccccc"}, ["t1", "t2"], query) == [("B", "t1", "2"), ("B", "t2", "2")]
    assert len(asked) == 2 and all(all(v in q for v in ("aaaaaaaa", "bbbbbbbb", "cccccccc")) for q in asked)


@pytest.mark.parametrize("answer", ["0", "0|0|0", "0|x"])
def test_an_answer_that_does_not_cover_every_value_is_not_clean(answer):
    with pytest.raises(RuntimeError):
        find_leaks({"A": "aaaaaaaa", "B": "bbbbbbbb"}, ["t1"], lambda sql: answer)
