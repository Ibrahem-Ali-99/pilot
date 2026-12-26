"""Seed tenants, API identities (hashed keys), connections and the published workflow into the real `pilot` DB (owner credentials; host-side)."""
import asyncio, hashlib, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from sqlalchemy import text
from pilot.db.engine import make_engine
from pilot.workflows.registration import definition
from pilot.workflows.store import publish_version, register_version

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import pilot_deploy as D  # noqa: E402
SEC = D.SECRETS
rd = lambda n: dict(l.strip().split("=", 1) for l in (SEC / n).read_text().splitlines() if "=" in l)


async def main():
    owner = D.database_url(); h = rd("harness.env")
    e = make_engine(owner)
    async with e.begin() as c:
        for t, key in (("ta", h["API_KEY_TENANT_A"]), ("tb", h["API_KEY_TENANT_B"])):
            await c.execute(text("INSERT INTO tenants(id,name) VALUES(:t,:t) ON CONFLICT DO NOTHING"), dict(t=t))
            await c.execute(text("INSERT INTO api_identities(tenant_id,name,key_sha256,roles) VALUES(:t,'dev-key',:h,ARRAY['operator','designer']) ON CONFLICT DO NOTHING"), dict(t=t, h=hashlib.sha256(key.encode()).hexdigest()))
            await c.execute(text("INSERT INTO connections(tenant_id,name,kind,base_origin,allowed_methods,secret_refs,connector) VALUES(:t,'crm','api','http://crm:8000',ARRAY['GET','PUT'],CAST('{\"bearer\":\"CRM_TOKEN\"}' AS jsonb),'sandbox_crm@1') ON CONFLICT DO NOTHING"), dict(t=t))
            await c.execute(text("INSERT INTO connections(tenant_id,name,kind,base_origin,allowed_methods,secret_refs,connector) VALUES(:t,'portal','browser','http://portal:8000',ARRAY['GET'],CAST('{\"username\":\"PORTAL_USER\",\"password\":\"PORTAL_PASSWORD\"}' AS jsonb),'legacy_portal@1') ON CONFLICT DO NOTHING"), dict(t=t))
    async with e.begin() as c:                      # deployment policy: approved destinations and secret names (owner role only)
        await c.execute(text("INSERT INTO approved_origins SELECT DISTINCT tenant_id, base_origin FROM connections ON CONFLICT DO NOTHING"))
        await c.execute(text("INSERT INTO secret_grants SELECT DISTINCT c.tenant_id, x.value FROM connections c, jsonb_each_text(c.secret_refs) x ON CONFLICT DO NOTHING"))
    for t in ("ta", "tb"):
        async with e.connect() as c:
            n = (await c.execute(text("SELECT count(*) FROM workflow_versions WHERE tenant_id=:t AND status='published' AND content_hash=:h"), dict(t=t, h=definition().content_hash()))).scalar_one()
        if not n:
            v = await register_version(e, t, definition()); await publish_version(e, t, "register_customer", v["version"]); print("published", t, v["version"])
    await e.dispose()

asyncio.run(main())
