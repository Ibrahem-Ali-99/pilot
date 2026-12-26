"""Phase 5 setup (idempotent, additive): demonstration tenant, supplier and procurement connections for every sandbox tenant, the published
supplier workflow, the other two workflows for the demonstration tenant, its accounts and its finalization approval policy.
Secrets are read from the git-ignored env files and never printed."""
import asyncio
import hashlib
import json
import pathlib
import secrets
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]; sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]
from sqlalchemy import text

import pilot_deploy as D
from pilot.auth import service as auth
from pilot.connectors import connections as C
from pilot.db.engine import make_engine
from pilot.workflows import fulfillment, registration, supplier
from pilot.workflows.store import publish_version, register_version
from pilot_install import put

SEC = D.SECRETS
TENANTS = ("ta", "tb", "demo")
NEW = [("procurement", "procurement@1", "http://procurement:8000", ["GET", "PUT"], lambda t: {"bearer": f"PROC_TOKEN_{t.upper()}"}),
       ("supplier_portal", "supplier_portal@1", "http://supplier:8000", ["GET"], lambda t: {"username": "SUP_USER", "password": "SUP_PASSWORD"})]
SHARED = [("crm", "sandbox_crm@1", "http://crm:8000", ["GET", "PUT"], lambda t: {"bearer": "CRM_TOKEN"}),
          ("portal", "legacy_portal@1", "http://portal:8000", ["GET"], lambda t: {"username": "PORTAL_USER", "password": "PORTAL_PASSWORD"}),
          ("oms", "order_management@1", "http://oms:8000", ["GET", "PUT"], lambda t: {"bearer": "OMS_TOKEN"}),
          ("warehouse", "warehouse_portal@1", "http://warehouse:8000", ["GET"], lambda t: {"username": "WH_USER", "password": "WH_PASSWORD"})]
DEMO_USERS = {"admin": ["administrator"], "oper": ["operator"], "appr": ["approver"], "audit": ["auditor"]}     # used by scripts and tests
# The people of the interface: sign-in name -> (role, display name).
PEOPLE = {"operator": ("operator", "Alex Morgan"), "approver": ("approver", "Maya Chen"), "auditor": ("auditor", "Samuel Reyes")}


async def main() -> None:
    harness = D.env("harness.env")
    operator = put(SEC, "operator.env", {f"P5_PASSWORD_DEMO_{n.upper()}": secrets.token_urlsafe(24) for n in DEMO_USERS}
                   | {f"PILOT_PASSWORD_{n.upper()}": secrets.token_urlsafe(18) for n in PEOPLE})
    e = make_engine(D.database_url())
    digest = lambda v: hashlib.sha256(v.encode()).hexdigest()
    async with e.begin() as c:
        await c.execute(text("INSERT INTO tenants(id,name) VALUES('demo','demo') ON CONFLICT DO NOTHING"))
        await c.execute(text("INSERT INTO api_identities(tenant_id,name,key_sha256,roles) VALUES('demo','dev-key',:h,ARRAY['operator','designer']) ON CONFLICT DO NOTHING"), dict(h=digest(harness["API_KEY_TENANT_DEMO"])))
        await c.execute(text("INSERT INTO api_identities (tenant_id,name,key_sha256,can_manage_integrations) VALUES ('demo','integration-operator',:h,true) ON CONFLICT DO NOTHING"), dict(h=digest(operator["INTEGRATION_KEY_DEMO"])))
    for t in TENANTS:
        wanted = NEW + (SHARED if t == "demo" else [])
        async with e.begin() as c:
            for _, _, origin, _, refs in wanted:
                await c.execute(text("INSERT INTO approved_origins VALUES (:t,:o) ON CONFLICT DO NOTHING"), dict(t=t, o=origin))
                for name in refs(t).values():
                    await c.execute(text("INSERT INTO secret_grants VALUES (:t,:n) ON CONFLICT DO NOTHING"), dict(t=t, n=name))
        have = {c["name"] for c in await C.list_all(e, t)}
        for name, connector, origin, methods, refs in wanted:
            if name not in have: await C.create(e, t, name, connector=connector, base_origin=origin, allowed_methods=methods, secret_refs=refs(t), actor="p5_setup")
        for d in [supplier.definition()] + ([registration.definition(), fulfillment.definition()] if t == "demo" else []):
            async with e.connect() as c:
                n = (await c.execute(text("SELECT count(*) FROM workflow_versions WHERE tenant_id=:t AND status='published' AND content_hash=:h"), dict(t=t, h=d.content_hash()))).scalar_one()
            if not n:
                v = await register_version(e, t, d); await publish_version(e, t, d.workflow_id, v["version"]); print("published", d.workflow_id, t, v["version"])
    async with e.connect() as c:
        users = {r[0] for r in await c.execute(text("SELECT username FROM users WHERE tenant_id='demo'"))}
    for name, roles in DEMO_USERS.items():
        if f"demo-{name}" not in users: await auth.create_user(e, "demo", f"demo-{name}", operator[f"P5_PASSWORD_DEMO_{name.upper()}"], roles, actor="p5_setup")
    for name, (role, display_name) in PEOPLE.items():
        if name not in users: await auth.create_user(e, "demo", name, operator[f"PILOT_PASSWORD_{name.upper()}"], [role], actor="p5_setup", display_name=display_name)
    async with e.begin() as c:
        await auth.set_actor(c, "p5_setup")
        rule = json.dumps({"requires_distinct": True, "risk": "high", "ttl_s": 3600})
        await c.execute(text("""INSERT INTO approval_policies (tenant_id, name, workflow_id, step_id, enabled, rule, updated_by)
              VALUES ('demo','supplier-finalization','register_supplier','finalize',true,CAST(:r AS jsonb),'p5_setup') ON CONFLICT (tenant_id, name) DO NOTHING"""), dict(r=rule))
    await e.dispose(); print("ok")


asyncio.run(main())
