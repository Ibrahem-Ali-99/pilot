"""One-command local installation: configuration, secrets, images, database, seed and published workflows. Safe to run again.

    python scripts/pilot_install.py                                             # the default installation (pilot_p1)
    python scripts/pilot_install.py --project pilot_iso --port-base 47300 --net 10.249     # a second, fully isolated one

Existing credentials and settings are never rewritten: only missing keys are added. Secret values are never printed.
Prerequisites: docs/FRESH_INSTALLATION.md."""
from __future__ import annotations

import argparse
import io
import os
import pathlib
import secrets
import socket
import subprocess
import sys
import tarfile
import time
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import pilot_deploy as D  # noqa: E402

SEEDS = ("p1_seed.py", "p3_setup.py", "p4_setup.py", "p2c_setup.py", "p5_setup.py")


def put(directory: pathlib.Path, name: str, values: dict[str, str]) -> dict[str, str]:
    """Add the keys that are missing; never change an existing one."""
    path = directory / name
    have = D.read_env(path)
    missing = {k: v for k, v in values.items() if k not in have}
    if missing:
        old = path.read_text(encoding="utf-8") if path.exists() else ""
        path.write_text(old + ("" if not old or old.endswith("\n") else "\n") + "".join(f"{k}={v}\n" for k, v in missing.items()), encoding="utf-8")
    return {**have, **missing}


def write_secrets(sec: pathlib.Path, *, port_base: int, net: str) -> None:
    sec.mkdir(parents=True, exist_ok=True)
    tok = lambda prefix, n=18: prefix + secrets.token_hex(n)
    pw = lambda: secrets.token_urlsafe(18)
    db_port = port_base + D.PORT_OFFSETS["postgres"]

    pg = put(sec, "pg.env", {"POSTGRES_PASSWORD": pw(), **{f"PILOT_PW_{k}": pw() for k in ("OWNER", "API", "WORKER", "EVALUATOR", "CRM_APP", "PORTAL_APP", "SANDBOX_ADMIN")}})
    url = lambda scheme, user, key, host, db: f"{scheme}://{user}:{pg[key]}@{host}/{db}"
    inside, outside = "postgres:5432", f"127.0.0.1:{db_port}"

    admin = put(sec, "harness.env", {"SANDBOX_ADMIN_TOKEN": tok("adm-")})["SANDBOX_ADMIN_TOKEN"]
    plane = lambda ip: {"SANDBOX_ADMIN_TOKEN": admin, "ADMIN_BIND": f"{net}.60.{ip}", "SANDBOX_DATA": "/data"}

    crm = put(sec, "crm.env", {"DATABASE_URL": url("postgresql", "crm_app", "PILOT_PW_CRM_APP", inside, "sandbox_crm"), "CRM_TOKEN": tok("crm-", 12), **plane(11)})
    portal = put(sec, "portal.env", {"DATABASE_URL": url("postgresql", "portal_app", "PILOT_PW_PORTAL_APP", inside, "sandbox_portal"),
                                     "PORTAL_USER": tok("portal-", 6), "PORTAL_PASSWORD": tok("pw-", 8), **plane(12)})
    oms = put(sec, "oms.env", {"OMS_TOKEN": tok("oms-", 24), **plane(13)})
    wh = put(sec, "warehouse.env", {"WH_USER": tok("wh-", 6), "WH_PASSWORD": pw(), **plane(14)})
    proc = put(sec, "procurement.env", {"PROC_TOKEN_TA": tok("proc-ta-", 24), "PROC_TOKEN_TB": tok("proc-tb-", 24), "PROC_TOKEN_DEMO": tok("proc-demo-", 24), **plane(15)})
    sup = put(sec, "supplier.env", {"SUP_USER": tok("sup-", 6), "SUP_PASSWORD": pw(), **plane(16)})

    harness = put(sec, "harness.env", {
        "SANDBOX_ADMIN_CRM_DSN": url("postgresql", "sandbox_admin", "PILOT_PW_SANDBOX_ADMIN", outside, "sandbox_crm"),
        "SANDBOX_ADMIN_PORTAL_DSN": url("postgresql", "sandbox_admin", "PILOT_PW_SANDBOX_ADMIN", outside, "sandbox_portal"),
        "API_KEY_TENANT_A": tok("pk-a-", 16), "API_KEY_TENANT_B": tok("pk-b-", 16), "API_KEY_TENANT_DEMO": tok("pk-demo-", 16),
        "CRM_TOKEN": crm["CRM_TOKEN"], "WEBHOOK_SECRET_ORDERS": secrets.token_hex(32)})

    put(sec, "owner.env", {"DATABASE_URL": url("postgresql+asyncpg", "pilot_owner", "PILOT_PW_OWNER", outside, "pilot")})
    put(sec, "api.env", {"DATABASE_URL": url("postgresql+asyncpg", "pilot_api", "PILOT_PW_API", inside, "pilot"), "SECRET_WEBHOOK_ORDERS": harness["WEBHOOK_SECRET_ORDERS"]})
    put(sec, "worker.env", {
        "DATABASE_URL": url("postgresql+asyncpg", "pilot_worker", "PILOT_PW_WORKER", inside, "pilot"),
        "SECRET_CRM_TOKEN": crm["CRM_TOKEN"], "SECRET_PORTAL_USER": portal["PORTAL_USER"], "SECRET_PORTAL_PASSWORD": portal["PORTAL_PASSWORD"],
        "SECRET_OMS_TOKEN": oms["OMS_TOKEN"], "SECRET_WH_USER": wh["WH_USER"], "SECRET_WH_PASSWORD": wh["WH_PASSWORD"],
        "SECRET_PROC_TOKEN_TA": proc["PROC_TOKEN_TA"], "SECRET_PROC_TOKEN_TB": proc["PROC_TOKEN_TB"], "SECRET_PROC_TOKEN_DEMO": proc["PROC_TOKEN_DEMO"],
        "SECRET_SUP_USER": sup["SUP_USER"], "SECRET_SUP_PASSWORD": sup["SUP_PASSWORD"],
        "PILOT_EVIDENCE_DIR": "/var/pilot/evidence", "PILOT_POLL_SECONDS": "0.5", "PILOT_WORKER_CONCURRENCY": "1"})
    put(sec, "evaluator.env", {
        "EVAL_PILOT_DSN": url("postgresql", "pilot_evaluator", "PILOT_PW_EVALUATOR", inside, "pilot"),
        "EVAL_CRM_DSN": url("postgresql", "pilot_evaluator", "PILOT_PW_EVALUATOR", inside, "sandbox_crm"),
        "EVAL_PORTAL_DSN": url("postgresql", "pilot_evaluator", "PILOT_PW_EVALUATOR", inside, "sandbox_portal"),
        "SENTINEL_EVALUATOR_ONLY": tok("EVAL-ONLY-", 8)})
    put(sec, "inference.env", {"PILOT_INFERENCE_TOKEN": secrets.token_hex(24)})
    put(sec, "operator.env", {**{f"INTEGRATION_KEY_{t}": tok(f"pk-int-{t.lower()}-", 16) for t in ("TA", "TB", "DEMO")}, **{f"OPERATOR_KEY_{t}": tok(f"pk-op-{t.lower()}-", 16) for t in ("TA", "TB")}})
    put(sec, "deploy.env", D.settings(D.PROJECT, port_base, net))


def run(*args: str, **kw) -> None:
    kw.setdefault("cwd", D.ROOT)
    r = subprocess.run(list(args), capture_output=True, text=True, encoding="utf-8", errors="replace", **kw)
    if r.returncode:
        tail = "\n".join((r.stdout + r.stderr).splitlines()[-25:])
        raise SystemExit(f"step failed ({' '.join(args[:6])} ...):\n{tail}")


def check_ports(port_base: int) -> None:
    for name, off in D.PORT_OFFSETS.items():
        with socket.socket() as s:
            try: s.bind(("127.0.0.1", port_base + off))
            except OSError: raise SystemExit(f"port {port_base + off} ({name}) is already in use; choose another --port-base") from None


def host_zoneinfo(image: str) -> None:
    """Windows has no system zone database; take the container's copy so host-side tests and scheduling tools agree with the services."""
    target = D.ROOT / ".data" / "zoneinfo"
    if os.name != "nt" or target.is_dir(): return
    raw = subprocess.run(["docker", "run", "--rm", "--network", "none", "--entrypoint", "tar", image, "-C", "/usr/share", "-chf", "-", "zoneinfo"], capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        tar.extractall(D.ROOT / ".data", filter="data")


def wait_ready(url: str, timeout: float = 120) -> None:
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen(url, timeout=3) as r:
                if r.status == 200: return
        except OSError: time.sleep(2)
    raise SystemExit(f"{url} did not become ready in {timeout:.0f}s")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--project", default=D.PROJECT); ap.add_argument("--port-base", type=int); ap.add_argument("--net")
    ap.add_argument("--secrets-only", action="store_true", help="generate missing configuration and stop")
    a = ap.parse_args()
    D.PROJECT, sec = a.project, D.secrets_dir(a.project)
    saved = D.read_env(sec / "deploy.env")
    isolated = a.project != D.DEFAULT_PROJECT
    port_base = a.port_base or int(saved.get("PILOT_PORT_BASE", D.DEFAULT_PORT_BASE))
    net = a.net or saved.get("PILOT_NET", D.DEFAULT_NET)
    if saved and (str(port_base), net) != (saved["PILOT_PORT_BASE"], saved["PILOT_NET"]):
        raise SystemExit("this installation already exists with other ports or subnets; reinstalling with different ones is not supported")
    if isolated and (port_base == D.DEFAULT_PORT_BASE or net == D.DEFAULT_NET):
        raise SystemExit("an isolated installation needs its own --port-base and --net")
    fresh = not sec.exists()
    if fresh: check_ports(port_base)
    for d in (D.ROOT / ".data", D.ROOT / "artifacts"): d.mkdir(exist_ok=True)
    write_secrets(sec, port_base=port_base, net=net)
    print(f"configuration ready: {sec.relative_to(D.ROOT)}")
    if a.secrets_only: return

    env = {**os.environ, "PILOT_PROJECT": a.project, **D.settings(a.project, port_base, net), "PYTHONPATH": os.pathsep.join([str(D.ROOT / "src"), str(D.ROOT)])}
    compose = ["docker", "compose", "-p", a.project, "-f", str(D.COMPOSE_DIR / "docker-compose.yml")]
    image = D.settings(a.project, port_base, net)["PILOT_IMAGE"]
    print("building the application image"); run(*compose, "build", "worker", env=env)
    host_zoneinfo(image)
    print("installing the test browser")          # the browser tests look for it under .browsers
    run(sys.executable, "-m", "playwright", "install", "chromium", env={**env, "PLAYWRIGHT_BROWSERS_PATH": str(D.ROOT / ".browsers")})
    print("starting PostgreSQL"); run(*compose, "up", "-d", "--wait", "postgres", env=env)
    owner = D.read_env(sec / "owner.env")["DATABASE_URL"].replace("@postgres:5432", f"@127.0.0.1:{port_base + D.PORT_OFFSETS['postgres']}")
    print("applying migrations"); run(sys.executable, "-m", "alembic", "-c", str(D.ROOT / "infra" / "alembic.ini"), "upgrade", "head", env={**env, "DATABASE_URL": owner})
    for script in SEEDS:
        print(f"seeding: {script}"); run(sys.executable, str(D.ROOT / "scripts" / script), env=env)
    print("starting services"); run(*compose, "up", "-d", env=env)
    wait_ready(f"http://127.0.0.1:{port_base}/ready")
    print(f"installed: {a.project}; API http://127.0.0.1:{port_base}")


if __name__ == "__main__":
    main()
