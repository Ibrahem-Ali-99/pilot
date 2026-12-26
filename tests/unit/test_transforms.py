"""Phase 3 typed transformations: deterministic, no expressions, strict about missing / malformed / incompatible values."""
import pytest
from pydantic import TypeAdapter, ValidationError

from pilot.workflows.transforms import Transform, TransformError, apply

T = TypeAdapter(Transform)


def run(spec: dict, **inputs):
    ctx = {"input": inputs, "steps": {}}
    return apply(T.validate_python(spec), ctx)


R = lambda n: {"ref": f"input.{n}"}


def test_select_and_rename():
    assert run({"op": "select", "source": R("o"), "fields": ["a"]}, o={"a": 1, "b": 2}) == {"a": 1}
    assert run({"op": "rename", "source": R("o"), "mapping": {"a": "x"}}, o={"a": 1, "b": 2}) == {"x": 1, "b": 2}


def test_normalize_is_ordered_and_string_only():
    assert run({"op": "normalize", "source": R("v"), "steps": ["trim", "collapse_ws", "upper"]}, v="  ab   c ") == "AB C"
    with pytest.raises(TransformError, match="string"):
        run({"op": "normalize", "source": R("v"), "steps": ["trim"]}, v=5)


def test_dates_accept_only_declared_formats():
    assert run({"op": "date", "source": R("d"), "formats": ["%d/%m/%Y"]}, d="03/02/2026") == "2026-02-03"
    for bad in ("2026-02-03", "31/02/2026", "", None):
        with pytest.raises(TransformError):
            run({"op": "date", "source": R("d"), "formats": ["%d/%m/%Y"]}, d=bad)


def test_numbers_reject_booleans_text_and_fractions():
    assert run({"op": "to_integer", "source": R("n")}, n=" 12 ") == 12
    for bad in (True, "12.5", "1e3", "twelve", [1], None, 12.5):
        with pytest.raises(TransformError):
            run({"op": "to_integer", "source": R("n")}, n=bad)


def test_missing_source_is_an_error_not_an_empty_value():
    with pytest.raises(TransformError, match="missing"):
        run({"op": "select", "source": R("nope"), "fields": ["a"]})
    with pytest.raises(TransformError, match="missing"):
        run({"op": "select", "source": R("o"), "fields": ["zz"]}, o={"a": 1})


def test_object_construction():
    assert run({"op": "object", "fields": {"k": R("a"), "c": {"literal": 1}}}, a="v") == {"k": "v", "c": 1}


LINES = [{"sku": "A", "qty": 2}, {"sku": "B", "qty": 1}]


@pytest.mark.parametrize("shipped,outcome", [
    ([{"sku": "B", "qty": 1}, {"sku": "A", "qty": 2}], "full"),
    ([{"sku": "A", "qty": 1}, {"sku": "A", "qty": 1}, {"sku": "B", "qty": 1}], "full"),
    ([{"sku": "A", "qty": 1}], "partial"),
    ([], "none"),
    ([{"sku": "A", "qty": 3}], "conflict"),
    ([{"sku": "Z", "qty": 1}], "conflict"),
])
def test_compare_quantities(shipped, outcome):
    got = run({"op": "compare_quantities", "ordered": R("o"), "fulfilled": R("f")}, o=LINES, f=shipped)
    assert got["outcome"] == outcome and got["ordered_units"] == 3


@pytest.mark.parametrize("bad", [[{"sku": "A", "qty": -1}], [{"sku": "A", "qty": "2"}], [{"sku": "", "qty": 1}], [{"qty": 1}], "A:2", [{"sku": "A", "qty": True}]])
def test_compare_quantities_rejects_malformed_lines(bad):
    with pytest.raises(TransformError):
        run({"op": "compare_quantities", "ordered": R("o"), "fulfilled": R("f")}, o=LINES, f=bad)


def test_unknown_operation_and_extra_keys_are_rejected():
    for spec in ({"op": "python", "code": "1"}, {"op": "select", "source": R("o"), "fields": ["a"], "code": "x"}):
        with pytest.raises(ValidationError):
            T.validate_python(spec)
