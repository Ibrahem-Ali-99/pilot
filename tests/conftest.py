from __future__ import annotations

import asyncio, os, pathlib, sys, uuid
import pytest, pytest_asyncio

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
import pilot_deploy as D  # noqa: E402
SECRETS = D.SECRETS
if (ROOT / ".data" / "zoneinfo").is_dir():          # Windows hosts have no system zone database
    import zoneinfo
    zoneinfo.reset_tzpath([str(ROOT / ".data" / "zoneinfo")])


def envfile(name: str) -> dict:
    p = SECRETS / name
    return dict(l.strip().split("=", 1) for l in p.read_text().splitlines() if "=" in l) if p.exists() else {}


def url_for(role_env: str, db: str) -> str:
    return D.database_url(role_env, db)


@pytest.fixture(scope="session")
def migtest_db_ready():
    """Fresh schema in the isolated pilot_migtest database via Alembic (also exercises upgrade)."""
    import subprocess, shutil
    owner = url_for("owner.env", "pilot_migtest")
    env = {**os.environ, "DATABASE_URL": owner}
    cfg = str(ROOT / "infra" / "alembic.ini")
    subprocess.run([sys.executable, "-m", "alembic", "-c", cfg, "downgrade", "base"], env=env, check=True, capture_output=True)
    subprocess.run([sys.executable, "-m", "alembic", "-c", cfg, "upgrade", "head"], env=env, check=True, capture_output=True)
    return owner


@pytest_asyncio.fixture(scope="session")
async def owner_engine(migtest_db_ready):
    from pilot.db.engine import make_engine
    e = make_engine(migtest_db_ready); yield e; await e.dispose()


@pytest_asyncio.fixture(scope="session")
async def worker_engine(migtest_db_ready):
    from pilot.db.engine import make_engine
    e = make_engine(url_for("worker.env", "pilot_migtest"), pool_size=8); yield e; await e.dispose()


@pytest_asyncio.fixture(scope="session")
async def api_engine(migtest_db_ready):
    from pilot.db.engine import make_engine
    e = make_engine(url_for("api.env", "pilot_migtest")); yield e; await e.dispose()


@pytest_asyncio.fixture(scope="session")
async def seeded(owner_engine):
    from sqlalchemy import text
    from pilot.workflows.registration import definition
    async with owner_engine.begin() as c:
        for t in ("ta", "tb"):
            await c.execute(text("INSERT INTO tenants (id,name) VALUES (:t,:t) ON CONFLICT DO NOTHING"), dict(t=t))
            for n, k, o in (("crm", "api", "http://crm:8000"), ("portal", "browser", "http://portal:8000")):
                await c.execute(text("INSERT INTO connections (tenant_id,name,kind,base_origin,allowed_methods,connector) VALUES (:t,:n,:k,:o,ARRAY['GET','PUT'],:c) ON CONFLICT DO NOTHING"), dict(t=t, n=n, k=k, o=o, c="sandbox_crm@1" if n == "crm" else "legacy_portal@1"))
    async with owner_engine.begin() as c:
        await c.execute(text("INSERT INTO secret_grants VALUES ('ta','WEBHOOK_TEST') ON CONFLICT DO NOTHING"))
    from pilot.workflows.store import register_version, publish_version
    out = {}
    for t in ("ta", "tb"):
        v = await register_version(owner_engine, t, definition()); await publish_version(owner_engine, t, "register_customer", v["version"]); out[t] = v
    return out


@pytest.fixture
def uniq():
    return lambda p="k": f"{p}-{uuid.uuid4().hex[:10]}"
