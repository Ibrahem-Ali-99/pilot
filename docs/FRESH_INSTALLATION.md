# Installation

The [README](../README.md) has the steps. The installer generates every credential and setting (kept out of version control in
`infra/compose/secrets/`), builds the image, creates the database, seeds accounts, connections and workflows, and starts the
services. It prints no secret values. Running it again only adds what is missing.

## A second, isolated installation

It has its own containers, networks, volumes, ports, image and credentials; the first installation is not touched.
Run `uv sync` as in the README, then:

```powershell
.venv-p1\Scripts\python.exe scripts\pilot_install.py --project pilot_iso --port-base 47300 --net 10.249
```
```powershell
$env:PILOT_PROJECT = "pilot_iso"
```
```powershell
.venv-p1\Scripts\python.exe scripts\pilot_demo.py seed
```
```powershell
powershell -ExecutionPolicy Bypass -File scripts\start.ps1 -Project pilot_iso
```

It opens <http://127.0.0.1:47300/app/>; its passwords are in `infra\compose\secrets-pilot_iso\operator.env`.

`--net A.B` must be two unused octets and `--port-base` must leave `base`..`base+14` free.

To remove an isolated installation **and its data** (check the project name first):

```powershell
docker compose -p pilot_iso -f infra\compose\docker-compose.yml down -v
```

then delete `infra\compose\secrets-pilot_iso\`.

## Limits

Secrets are plain files readable by the computer's administrator. There is no TLS, and every port is bound to this computer
only: do not expose it to a network.
