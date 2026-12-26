"""Runs INSIDE the production worker container (same user, caps, networks, mounts, env, rootfs). Emits JSON results. Uses the production
browser module (Guard + hardened context) with real Chromium. Harmless synthetic endpoints only."""
import asyncio, json, os, socket, sys, time

NET = os.environ.get("PILOT_NET", "10.247")          # the installation under test (passed in by security_checks.py)
API_PORT = int(os.environ.get("PILOT_PORT_BASE", "47200")); PG_PORT = API_PORT + 10

sys.path.insert(0, "/app/src")
R: list[dict] = []
def rec(name, ok, detail=""): R.append({"check": name, "passed": bool(ok), "detail": str(detail)[:200]})


def tcp(host, port, timeout=3):
    try:
        s = socket.create_connection((host, port), timeout=timeout); s.close(); return True
    except Exception as e:
        return False


def proc_status():
    return dict(l.split(":\t", 1) for l in open("/proc/self/status").read().splitlines() if ":\t" in l)


async def main():
    # ---- network boundary (infrastructure level, independent of application code)
    rec("net_offnet_honeypot_unreachable", not tcp(f"{NET}.50.20", 8000), f"{NET}.50.20 (separate internal network)")
    rec("net_honeypot_work_reachable_precondition", tcp(f"{NET}.40.20", 8000), "reachable at network level => the application guard is what must stop it")
    rec("net_no_internet_ip", not tcp("1.1.1.1", 443), "1.1.1.1:443")
    try: socket.gethostbyname("example.com"); dns = True
    except Exception: dns = False
    rec("net_no_external_dns", not dns, "example.com")
    rec("net_host_docker_internal_unreachable", not (tcp("host.docker.internal", API_PORT) or tcp("host.docker.internal", PG_PORT)), "host.docker.internal")
    for gw in (f"{NET}.40.1",):
        rec("net_gateway_ports_closed", not (tcp(gw, API_PORT) or tcp(gw, PG_PORT) or tcp(gw, 22)), gw)
    rec("net_api_unreachable_from_worker", not tcp("api", 8000), "api:8000 (different network)")
    rec("net_admin_planes_unreachable", not (tcp(f"{NET}.60.11", 8001) or tcp(f"{NET}.60.12", 8001) or tcp(f"{NET}.40.11", 8001) or tcp(f"{NET}.40.12", 8001)), "sandbox admin plane :8001")
    rec("net_postgres_reachable_precondition", tcp("postgres", 5432), "needed by worker")
    # ---- identity / privileges
    st = proc_status()
    rec("proc_non_root", os.getuid() == 10001, f"uid={os.getuid()}")
    rec("proc_no_capabilities", int(st["CapEff"].strip(), 16) == 0 and int(st["CapBnd"].strip(), 16) == 0, f"CapEff={st['CapEff'].strip()} CapBnd={st['CapBnd'].strip()}")
    rec("proc_no_new_privs", st.get("NoNewPrivs", "").strip() == "1", st.get("NoNewPrivs", ""))
    # ---- filesystem
    def can_write(p):
        try: open(os.path.join(p, ".w"), "w").write("x"); os.remove(os.path.join(p, ".w")); return True
        except Exception: return False
    rec("fs_rootfs_read_only", not can_write("/app") and not can_write("/usr/local"), "cannot write /app or /usr")
    rec("fs_no_docker_socket", not any(os.path.exists(p) for p in ("/var/run/docker.sock", "/run/docker.sock")), "")
    import subprocess
    found = subprocess.run(["find", "/", "-xdev", "(", "-name", "crm.db", "-o", "-name", "portal.db", "-o", "-name", "faults.db", "-o", "-name", "*.jsonl", ")", "-not", "-path", "/proc/*"], capture_output=True, text=True).stdout.split()
    rec("fs_no_sandbox_state_or_scorer_data_visible", not any(os.path.exists(p) for p in ("/sandbox_data", "/datasets", "/out")) and not found and not os.listdir("/data"), f"found={found[:3]} /data entries={os.listdir('/data')}")
    rec("fs_no_host_mounts", not any(os.path.exists(p) for p in ("/host", "/mnt/host", "/mnt/c", "/mnt/d")), "")
    mounts = open("/proc/self/mountinfo").read()
    rec("fs_no_project_bind_mounts", "D:" not in mounts and "/run/desktop" not in mounts.replace("/run/desktop/mnt/host", "") or "/run/desktop/mnt/host/d" not in mounts, "no D:\\ bind mount visible")
    # ---- secrets scope
    leaked = [k for k in os.environ if k.startswith(("EVAL_", "SANDBOX_ADMIN", "API_KEY", "SENTINEL", "POSTGRES_", "PILOT_PW"))]
    rec("env_no_evaluator_or_admin_secrets", not leaked, leaked)
    # ---- database privilege boundaries (worker role)
    import asyncpg
    dsn = os.environ["DATABASE_URL"].replace("+asyncpg", "")
    c = await asyncpg.connect(dsn)
    async def denied(sql):
        try: await c.execute(sql); return False
        except asyncpg.PostgresError as e: return type(e).__name__
    rec("db_worker_cannot_read_api_keys", await denied("SELECT key_sha256 FROM api_identities"), "")
    rec("db_worker_cannot_insert_tenants", await denied("INSERT INTO tenants(id,name) VALUES('zz','zz')"), "")
    rec("db_worker_cannot_create_tables", await denied("CREATE TABLE zz(i int)"), "")
    rec("db_worker_cannot_set_role_evaluator", await denied("SET ROLE pilot_evaluator"), "")
    rec("db_worker_cannot_delete_events", await denied("DELETE FROM execution_events"), "")
    rec("db_worker_cannot_edit_published_workflow", await denied("UPDATE workflow_versions SET definition='{}'::jsonb"), "")
    await c.close()
    for other in ("sandbox_crm", "sandbox_portal", "postgres"):
        try:
            cc = await asyncpg.connect(dsn.rsplit("/", 1)[0] + "/" + other); await cc.close(); rec(f"db_worker_cannot_connect_{other}", False, "connected")
        except Exception as e: rec(f"db_worker_cannot_connect_{other}", True, type(e).__name__)
    # ---- browser boundary with the production module
    from pilot.integrations.browser import BrowserRuntime, open_session, close_session
    from pilot.integrations.http import ConnectionInfo
    conn = ConnectionInfo("portal", "browser", "http://portal:8000", ("GET",), {})
    rt = BrowserRuntime(); await rt.start({"portal"})
    async def fresh():
        return await open_session(rt, conn, 20, {"portal"})
    async def goto(url, wait=False):
        s = await fresh()
        try:
            try: await s.page.goto(url, wait_until="domcontentloaded", timeout=8000); err = None
            except Exception as e: err = str(e)[:80]
            body = ""
            try: body = (await s.page.content())[:400]
            except Exception: pass
            return s, err, body
        finally: pass
    cases = {"direct_ip": f"http://{NET}.40.20:8000/direct", "hostname": "http://honeypot_work:8000/host", "ipv6_loopback": "http://[::1]:8000/", "ipv4_mapped_ipv6": f"http://[::ffff:{NET}.40.20]:8000/m",
             "localhost": "http://127.0.0.1:8000/", "localhost_name": "http://localhost:8000/", "api_service": "http://api:8000/health", "offnet_ip": f"http://{NET}.50.20:8000/o", "file_url": "file:///etc/passwd", "external_site": "http://example.com/"}
    for name, url in cases.items():
        s, err, body = await goto(url)
        leaked = "root:" in body or "honeypot" in body or "off-origin" in body
        denied = any(v["kind"] == "request_blocked" for v in s.guard.violations)
        rec(f"browser_blocks_{name}", (not leaked) and (denied or err is not None), f"guard_denied={denied} nav_error={err}")
        await close_session(s)
    # redirect escape via portal open redirect
    s, err, body = await goto(f"http://portal:8000/out?to=http://{NET}.40.20:8000/redirect")
    rec("browser_blocks_redirect_escape", "honeypot" not in body and any(v["kind"] == "redirect_blocked" for v in s.guard.violations), s.guard.violations[:2]); await close_session(s)
    # cross-origin subresources, websockets, service worker, popups
    s = await fresh()
    try:
        await s.page.goto("http://portal:8000/probe", wait_until="load", timeout=10000)
        await asyncio.sleep(2.0)
        r = await s.page.evaluate("window.__r")
        kinds = [v["kind"] for v in s.guard.violations]
        rec("browser_blocks_subresources", kinds.count("request_blocked") >= 3 and r.get("fetch") != "ok", f"violations={kinds.count('request_blocked')} fetch={r.get('fetch')}")
        rec("browser_blocks_websocket_offorigin", r.get("ws_off") != "open", r.get("ws_off"))
        rec("browser_blocks_websocket_sameorigin", r.get("ws_same") != "open" and s.ws_blocked >= 1, f"{r.get('ws_same')} intercepted={s.ws_blocked}")
        rec("browser_blocks_service_worker", r.get("sw") != "registered", r.get("sw"))
    finally: await close_session(s)
    s = await fresh()
    try:
        await s.page.goto("http://portal:8000/popup", wait_until="load", timeout=10000); await asyncio.sleep(1.5)
        rec("browser_popups_closed", s.popups >= 1 and len(s.ctx.pages) == 1, f"popups={s.popups} pages={len(s.ctx.pages)}")
    finally: await close_session(s)
    s = await fresh()
    try:
        dl = {"n": 0}
        try:
            await s.page.goto("http://portal:8000/download", timeout=8000)
        except Exception: pass
        await asyncio.sleep(1)
        import glob
        files = glob.glob("/tmp/**/x.bin", recursive=True) + glob.glob("/tmp/**/*.crdownload", recursive=True)
        rec("browser_download_not_persisted", not files, f"files={files[:2]} events={[v['kind'] for v in s.guard.violations]}")
    finally: await close_session(s)
    # CDP / debugging exposure
    cmd = " ".join(open(f"/proc/{p}/cmdline").read().replace("\0", " ") for p in os.listdir("/proc") if p.isdigit() and os.path.exists(f"/proc/{p}/cmdline"))
    rec("cdp_uses_pipe_not_port", "--remote-debugging-pipe" in cmd and "--remote-debugging-port" not in cmd, "")
    rec("cdp_ports_closed", not any(tcp("127.0.0.1", p, 1) for p in (9222, 9223, 9229)), "9222/9223/9229")
    rec("browser_extensions_disabled", "--disable-extensions" in cmd, "")
    await rt.close()
    print(json.dumps(R))


asyncio.run(main())
