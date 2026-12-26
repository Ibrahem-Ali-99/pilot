"""The pre-publication scan must see a secret of this installation and a private key, and must not flag reserved test addresses."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "scripts"))
import publish_scan as S  # noqa: E402


def test_it_finds_planted_material_and_never_returns_the_secret():
    value = b"s3cret-value-for-this-test"
    hits = S.scan(b"a " + value + b" b\n-----BEGIN " + b"PRIVATE KEY-----\nperson@" + b"Some-Company.COM\n", {value: "x.env:TOKEN"})
    kinds = {k for k, _ in hits}
    assert {"THIS INSTALLATION'S SECRET x.env:TOKEN", "private key", "e-mail address outside reserved domains"} <= kinds
    assert all(value.decode() not in sample for _, sample in hits)


def test_reserved_test_addresses_are_not_personal_data():
    assert S.scan(b"a@example.test B@EXAMPLE.COM c@example.org", {}) == []
