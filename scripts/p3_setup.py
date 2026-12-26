"""Phase 3 local setup (idempotent): sandbox secrets, migrations on the dev `pilot` database, order/warehouse connections for the sandbox tenants,
an integration-operator identity and the published fulfilment workflow. Secrets are random, written only to git-ignored env files, never printed."""
import asyncio
import hashlib
import os
import pathlib
import secrets
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT / "src"))
from sqlalchemy import text

from pilot.connectors import connections as C
from pilot.db.engine import make_engine
from pilot.workflows.fulfillment import definition
from pilot.workflows.store import publish_version, register_version

sys.path.insert(0, str(ROOT / "scripts"))
import pilot_deploy as D  # noqa: E402
SEC = D.SECRETS
rd = lambda p: dict(l.strip().split("=", 1) for l in p.read_text().splitlines() if "=" in l) if p.exists() else {}


def put(name: str, values: dict) -> dict:
    """Add missing keys only; existing secrets are never rewritten."""
    path = SEC / name; have = rd(path)
    missing = {k: v for k, v in values.items() if k not in have}
    if missing:
        old = path.read_text() if path.exists() else ""
        path.write_text(old + ("" if not old or old.endswith("\n") else "\n") + "".join(f"{k}={v}\n" for k, v in missing.items()))
    return {**have, **missing}


def secrets_files() -> None:
    admin = rd(SEC / "harness.env")["SANDBOX_ADMIN_TOKEN"]
    oms = put("oms.env", {"OMS_TOKEN": "oms-" + secrets.token_hex(24), "SANDBOX_ADMIN_TOKEN": admin, "ADMIN_BIND": f"{D.NET}.60.13", "SANDBOX_DATA": "/data"})
    wh = put("warehouse.env", {"WH_USER": "wh-clerk", "WH_PASSWORD": secrets.token_urlsafe(18), "SANDBOX_ADMIN_TOKEN": admin, "ADMIN_BIND": f"{D.NET}.60.14", "SANDBOX_DATA": "/data"})
    put("worker.env", {"SECRET_OMS_TOKEN": oms["OMS_TOKEN"], "SECRET_WH_USER": wh["WH_USER"], "SECRET_WH_PASSWORD": wh["WH_PASSWORD"]})
    hook = put("harness.env", {"WEBHOOK_SECRET_ORDERS": secrets.token_hex(32)})["WEBHOOK_SECRET_ORDERS"]
    put("api.env", {"SECRET_WEBHOOK_ORDERS": hook})
    put("operator.env", {f"INTEGRATION_KEY_{t}": f"pk-int-{t.lower()}-{secrets.token_hex(16)}" for t in ("TA", "TB")})


async def main() -> None:
    secrets_files()
    url = D.database_url()
    subprocess.run([sys.executable, "-m", "alembic", "-c", str(ROOT / "infra/alembic.ini"), "upgrade", "head"], env={**os.environ, "DATABASE_URL": url}, check=True)
    keys = rd(SEC / "operator.env"); e = make_engine(url)
    async with e.begin() as c:
        for t in ("ta", "tb"):
            await c.execute(text("INSERT INTO api_identities (tenant_id,name,key_sha256,can_manage_integrations) VALUES (:t,'integration-operator',:h,true) ON CONFLICT DO NOTHING"),
                            dict(t=t, h=hashlib.sha256(keys[f"INTEGRATION_KEY_{t.upper()}"].encode()).hexdigest()))
            for origin in ("http://oms:8000", "http://warehouse:8000"):
                await c.execute(text("INSERT INTO approved_origins VALUES (:t,:o) ON CONFLICT DO NOTHING"), dict(t=t, o=origin))
            for name in ("OMS_TOKEN", "WH_USER", "WH_PASSWORD", "WEBHOOK_ORDERS"):
                await c.execute(text("INSERT INTO secret_grants VALUES (:t,:n) ON CONFLICT DO NOTHING"), dict(t=t, n=name))
    for t in ("ta", "tb"):
        have = {c["name"] for c in await C.list_all(e, t)}
        if "oms" not in have: await C.create(e, t, "oms", connector="order_management@1", base_origin="http://oms:8000", allowed_methods=["GET", "PUT"], secret_refs={"bearer": "OMS_TOKEN"}, actor="p3_setup")
        if "warehouse" not in have: await C.create(e, t, "warehouse", connector="warehouse_portal@1", base_origin="http://warehouse:8000", allowed_methods=["GET"], secret_refs={"username": "WH_USER", "password": "WH_PASSWORD"}, actor="p3_setup")
        async with e.connect() as c:
            n = (await c.execute(text("SELECT count(*) FROM workflow_versions WHERE tenant_id=:t AND status='published' AND content_hash=:h"), dict(t=t, h=definition().content_hash()))).scalar_one()
        if not n:
            v = await register_version(e, t, definition()); await publish_version(e, t, "sync_fulfillment", v["version"]); print("published sync_fulfillment", t, v["version"])
    await e.dispose(); print("ok")


asyncio.run(main())
