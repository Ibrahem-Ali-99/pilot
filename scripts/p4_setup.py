"""Phase 4 local setup (idempotent): migration 0005 on the dev `pilot` database, local human accounts for the sandbox tenants and the published
workflow versions. Passwords are random, written only to the git-ignored operator.env, never printed."""
import asyncio
import os
import pathlib
import secrets
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]; sys.path[:0] = [str(ROOT / p) for p in ("src", "benchmarks/phase2b", "benchmarks/phase2")]
from sqlalchemy import text

from adaptive_workflow import definition_adaptive
from pilot.auth import service as auth
from pilot.db.engine import make_engine
from pilot.workflows.fulfillment import definition
from pilot.workflows.store import publish_version, register_version

sys.path.insert(0, str(ROOT / "scripts"))
import pilot_deploy as D  # noqa: E402
SEC = D.SECRETS
rd = lambda p: dict(line.strip().split("=", 1) for line in p.read_text().splitlines() if "=" in line) if p.exists() else {}
USERS = {"ta": {"admin": ["administrator"], "oper": ["operator"], "appr": ["approver"], "appr2": ["approver", "operator"], "audit": ["auditor"], "design": ["designer"]},
         "tb": {"admin": ["administrator"], "audit": ["auditor"], "design": ["designer"], "oper": ["operator"], "appr": ["approver"]}}


def passwords() -> dict:
    path = SEC / "operator.env"; have = rd(path)
    missing = {f"P4_PASSWORD_{t}_{n}".upper(): secrets.token_urlsafe(24) for t, us in USERS.items() for n in us if f"P4_PASSWORD_{t}_{n}".upper() not in have}
    if missing:
        old = path.read_text()
        path.write_text(old + ("" if old.endswith("\n") else "\n") + "".join(f"{k}={v}\n" for k, v in missing.items()))
    return {**have, **missing}


async def main() -> None:
    url = D.database_url()
    subprocess.run([sys.executable, "-m", "alembic", "-c", str(ROOT / "infra/alembic.ini"), "upgrade", "head"], env={**os.environ, "DATABASE_URL": url}, check=True)
    pw, e = passwords(), make_engine(url)
    for t, users in USERS.items():
        async with e.connect() as c:
            have = {r[0] for r in await c.execute(text("SELECT username FROM users WHERE tenant_id=:t"), dict(t=t))}
        for name, roles in users.items():
            if f"p4-{name}" not in have: await auth.create_user(e, t, f"p4-{name}", pw[f"P4_PASSWORD_{t}_{name}".upper()], roles, actor="p4_setup")
        for d in (definition(), definition_adaptive("legacy")):
            async with e.connect() as c:
                n = (await c.execute(text("SELECT count(*) FROM workflow_versions WHERE tenant_id=:t AND status='published' AND content_hash=:h"), dict(t=t, h=d.content_hash()))).scalar_one()
            if not n:
                v = await register_version(e, t, d); await publish_version(e, t, d.workflow_id, v["version"]); print("published", d.workflow_id, t, v["version"])
    await e.dispose(); print("ok")


asyncio.run(main())
