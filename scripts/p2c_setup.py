"""Phase 2C local setup: apply migrations to the dev `pilot` database and create one mapping-operator identity per sandbox tenant.
Keys are random, stored only in infra/compose/secrets/operator.env (git-ignored). Idempotent."""
import asyncio, hashlib, os, pathlib, secrets, subprocess, sys

ROOT = pathlib.Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT / "src"))
from sqlalchemy import text
from pilot.db.engine import make_engine

sys.path.insert(0, str(ROOT / "scripts"))
import pilot_deploy as D  # noqa: E402
SEC = D.SECRETS
rd = lambda p: dict(l.strip().split("=", 1) for l in p.read_text().splitlines() if "=" in l)


async def main():
    url = rd(SEC / "owner.env")["DATABASE_URL"]
    subprocess.run([sys.executable, "-m", "alembic", "-c", str(ROOT / "infra/alembic.ini"), "upgrade", "head"], env={**os.environ, "DATABASE_URL": url}, check=True)
    f = SEC / "operator.env"
    from pilot_install import put
    put(SEC, "operator.env", {f"OPERATOR_KEY_{t.upper()}": f"pk-op-{t}-{secrets.token_hex(16)}" for t in ("ta", "tb")})
    keys = rd(f); e = make_engine(url)
    async with e.begin() as c:
        for t in ("ta", "tb"):
            await c.execute(text("INSERT INTO api_identities (tenant_id, name, key_sha256, can_manage_mappings, roles) VALUES (:t, 'mapping-operator', :h, true, ARRAY['operator']) ON CONFLICT DO NOTHING"),
                            dict(t=t, h=hashlib.sha256(keys[f"OPERATOR_KEY_{t.upper()}"].encode()).hexdigest()))
    await e.dispose(); print("ok")


asyncio.run(main())
