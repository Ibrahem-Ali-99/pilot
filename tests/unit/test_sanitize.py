from pilot.evidence.sanitize import sanitize


def test_sensitive_keys_and_bearer_values_redacted():
    out = sanitize({"password": "hunter2", "Authorization": "Bearer abc.def", "cookie": "sid=1", "note": "Bearer abc.def leaked", "nested": {"api_key": "k", "ok": 1}})
    assert out["password"] == "<redacted>" and out["Authorization"] == "<redacted>" and out["cookie"] == "<redacted>"
    assert "abc.def" not in out["note"] and out["nested"]["api_key"] == "<redacted>" and out["nested"]["ok"] == 1


def test_bounds():
    assert len(sanitize("x" * 5000)) <= 200
    assert len(sanitize(list(range(500)))) <= 40
    deep = cur = {}
    for _ in range(20): cur["a"] = {}; cur = cur["a"]
    assert "<truncated>" in str(sanitize(deep))
