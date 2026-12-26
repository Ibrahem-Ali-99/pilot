# PILOT

**Moves approved records into business applications that have no integration, and proves what happened.**

## The problem

A customer, order or supplier is approved in one system and then typed by hand into another that has no API. It is slow, people
make mistakes, and when something times out nobody knows whether it was saved, so it gets entered twice or not at all.

## What PILOT does

- Reads the approved record, checks it against written rules, and enters it in the other application through its API or its screens.
- Reads it back before calling it done. If it cannot prove the outcome, it says so and does not repeat the write.
- Stops for a person where a rule requires it. The approval covers exactly the values and documents shown.
- Keeps a timeline and evidence for every run. No AI is needed to run it.

```mermaid
flowchart LR
    S["Source system<br/>CRM, orders, procurement"] -->|read| W["PILOT worker<br/>fixed steps, checks"]
    W -->|write once| T["Target application<br/>API or browser"]
    T -->|read back| W
    W <--> D[("PostgreSQL<br/>runs, evidence, approvals")]
    A["API and web interface"] <--> D
    P(("Person")) -->|approve, reject, resolve| A
```

Three workflows: customer registration, order fulfilment, and supplier registration with documents.

| | |
|---|---|
| ![Overview](docs/screenshots/overview.png) | ![A run, stage by stage](docs/screenshots/run.png) |
| ![An approval, with record, documents and decision](docs/screenshots/approvals.png) | ![Exceptions](docs/screenshots/exceptions.png) |
| ![Runs](docs/screenshots/runs.png) | ![Sign in](docs/screenshots/sign-in.png) |

PILOT runs here on sample business systems built for this project; its test results and missed targets are in the
[case study](docs/CASE_STUDY.md).

## Run it

Needs Windows 11, Docker Desktop and [uv](https://docs.astral.sh/uv/), about 3 GB of disk and 3.5 GB of free memory.
Everything listens on this computer only. The first run downloads base images, Python packages and a test browser.

```powershell
$env:UV_PROJECT_ENVIRONMENT = ".venv-p1"
```
```powershell
uv sync --python 3.12 --group dev
```
```powershell
.venv-p1\Scripts\python.exe scripts\pilot_install.py
```
```powershell
.venv-p1\Scripts\python.exe scripts\pilot_demo.py seed
```
```powershell
powershell -ExecutionPolicy Bypass -File scripts\start.ps1
```

Then open <http://127.0.0.1:47200/app/> and sign in as `operator`, `approver` or `auditor`. Their generated passwords are
the `PILOT_PASSWORD_*` lines of `infra\compose\secrets\operator.env`. Start a run on the **New run** page.

### A filled installation

For a console with a couple of hours of history, install a second, separate one and fill it with real runs. Filling takes
about two hours, because each run is submitted and decided when it happens.

```powershell
.venv-p1\Scripts\python.exe scripts\pilot_install.py --project pilot_show --port-base 47400 --net 10.248
```
```powershell
.venv-p1\Scripts\python.exe scripts\showcase.py
```
```powershell
powershell -ExecutionPolicy Bypass -File scripts\start-showcase.ps1
```

`scripts\showcase-approvals.ps1` adds three fresh requests that wait for approval.

Working on the interface: `cd web`, `npm ci`, `npm run dev`. Tests (stack running): `python -m pytest`, and
`python -m pytest tests/browser` for the interface. The first resets the sample applications, so run `pilot_demo.py seed` again afterwards.
The interface is built on [TailAdmin](web/src/tailadmin/LICENSE.md) (MIT).

## More

[Case study](docs/CASE_STUDY.md) - [Demo script](docs/DEMO_SCRIPT.md) - [Architecture](docs/ARCHITECTURE.md) - [Installation](docs/FRESH_INSTALLATION.md)
