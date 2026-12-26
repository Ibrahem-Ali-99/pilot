"""The built web interface is served by the API under /app/, with a strict content security policy, and never shadows the API."""
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.api.web import mount_web


def build(tmp_path, files=True):
    if files:
        (tmp_path / "assets").mkdir()
        (tmp_path / "index.html").write_text("<!doctype html><title>PILOT</title>", encoding="utf-8")
        (tmp_path / "assets" / "a.js").write_text("1", encoding="utf-8")
    app = FastAPI()

    @app.get("/v1/ping")
    def ping():
        return {"ok": True}

    mount_web(app, tmp_path)
    return TestClient(app)


def test_the_app_is_served_with_a_strict_policy(tmp_path):
    c = build(tmp_path)
    for path in ("/app/", "/app/assets/a.js"):
        r = c.get(path)
        assert r.status_code == 200
        policy = r.headers["content-security-policy"]
        assert "default-src 'self'" in policy and "frame-ancestors 'none'" in policy and "unsafe" not in policy
        assert r.headers["x-content-type-options"] == "nosniff" and r.headers["referrer-policy"] == "no-referrer"
    assert c.get("/", follow_redirects=False).headers["location"] == "/app/"


def test_the_api_is_not_shadowed_and_nothing_outside_the_build_is_served(tmp_path):
    c = build(tmp_path)
    assert c.get("/v1/ping").json() == {"ok": True} and "content-security-policy" not in c.get("/v1/ping").headers
    assert c.get("/app/..%2F..%2Fpyproject.toml").status_code == 404


def test_an_installation_without_a_built_interface_still_starts(tmp_path):
    assert build(tmp_path, files=False).get("/app/").status_code == 404
