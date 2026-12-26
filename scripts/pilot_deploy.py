"""Which local installation host-side tools talk to: compose project, loopback ports, subnets and secrets directory.

Default = the original installation (`pilot_p1`, ports 47200+, 10.247.x, infra/compose/secrets). `PILOT_PROJECT=<name>` selects an isolated one
installed with scripts/pilot_install.py, whose settings live in infra/compose/secrets-<name>/deploy.env. Holds no credentials itself."""
from __future__ import annotations

import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
COMPOSE_DIR = ROOT / "infra" / "compose"
DEFAULT_PROJECT, DEFAULT_PORT_BASE, DEFAULT_NET = "pilot_p1", 47200, "10.247"
PORT_OFFSETS = {"api": 0, "crm": 2, "portal": 4, "oms": 6, "warehouse": 8, "postgres": 10, "procurement": 12, "supplier": 14}


def secrets_dir(project: str) -> pathlib.Path:
    return COMPOSE_DIR / ("secrets" if project == DEFAULT_PROJECT else f"secrets-{project}")


def read_env(path: pathlib.Path) -> dict[str, str]:
    if not path.exists(): return {}
    return dict(line.strip().split("=", 1) for line in path.read_text(encoding="utf-8").splitlines() if "=" in line and not line.startswith("#"))


def settings(project: str, port_base: int, net: str) -> dict[str, str]:
    """The compose interpolation variables of one installation."""
    out = {"PILOT_PROJECT": project, "PILOT_PORT_BASE": str(port_base), "PILOT_NET": net, "PILOT_SECRETS_REL": secrets_dir(project).name,
           "PILOT_IMAGE": "pilot_p1/app:phase1" if project == DEFAULT_PROJECT else f"{project}/app:local"}
    out.update({f"PILOT_PORT_{name.upper()}": str(port_base + off) for name, off in PORT_OFFSETS.items()})
    return out


PROJECT = os.environ.get("PILOT_PROJECT", DEFAULT_PROJECT)
SECRETS = secrets_dir(PROJECT)
_saved = read_env(SECRETS / "deploy.env")
PORT_BASE = int(_saved.get("PILOT_PORT_BASE", DEFAULT_PORT_BASE))
NET = _saved.get("PILOT_NET", DEFAULT_NET)
SETTINGS = settings(PROJECT, PORT_BASE, NET)


def port(service: str) -> int:
    return PORT_BASE + PORT_OFFSETS[service]


def url(service: str) -> str:
    return f"http://127.0.0.1:{port(service)}"


def container(service: str) -> str:
    return f"{PROJECT}-{service}-1"


def compose() -> list[str]:
    """`docker compose` for this installation. The interpolation variables are exported so that compose substitutes them."""
    os.environ.update(SETTINGS)
    return ["docker", "compose", "-p", PROJECT, "-f", str(COMPOSE_DIR / "docker-compose.yml")]


def env(name: str) -> dict[str, str]:
    return read_env(SECRETS / name)


def database_url(role_env: str = "owner.env", db: str | None = None) -> str:
    """Host-side URL of this installation's PostgreSQL for the role in `role_env`."""
    u = env(role_env)["DATABASE_URL"].replace("@postgres:5432", f"@127.0.0.1:{port('postgres')}")
    return u if db is None else u.rsplit("/", 1)[0] + "/" + db
