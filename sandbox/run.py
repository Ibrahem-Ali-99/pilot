"""Starts the sandbox service (app on :8000, token-protected admin plane on ADMIN_BIND:8001) in one process."""
import asyncio, os, sys
import uvicorn

kind = sys.argv[1]
sys.path.insert(0, "/app/sandbox/common")
APPS = {"crm": ("crm", "crm_app:app"), "portal": ("legacy_portal", "portal_app:app"), "oms": ("orders", "oms_app:app"), "warehouse": ("orders", "warehouse_app:app"),
        "procurement": ("supplier", "procurement_app:app"), "supplier": ("supplier", "supplier_portal_app:app")}
folder, app_path = APPS[kind]
sys.path.insert(0, f"/app/sandbox/{folder}")

async def main():
    servers = [uvicorn.Server(uvicorn.Config(app_path, host="0.0.0.0", port=8000, log_level="warning", access_log=False)),
               uvicorn.Server(uvicorn.Config("admin_app:app", host=os.environ["ADMIN_BIND"], port=8001, log_level="warning", access_log=False))]
    await asyncio.gather(*(s.serve() for s in servers))

asyncio.run(main())
