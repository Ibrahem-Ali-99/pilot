# Architecture

One Python code base runs as separate processes, each with the least access it needs.

| Part | Code | Does |
|---|---|---|
| API | `apps/api` | Sign-in, roles, submitting runs, approvals, exceptions, audit; serves the web interface |
| Worker | `apps/worker` | Claims a run under a lease and executes its fixed steps (HTTP and browser) |
| PostgreSQL | `infra/migrations` | The only durable state: runs, steps, intents, evidence, approvals, audit |
| Web interface | `web` | React, TailAdmin; holds the session token in `sessionStorage` only |
| Sample business systems | `sandbox` | CRM, portal, order system, warehouse, procurement, supplier portal |

## How a write stays safe

1. The workflow is data: published, versioned steps. A run is pinned to one version.
2. Before writing, the worker records the **intent**. After writing, it **reads the result back**.
3. If the outcome is unknown (timeout, crash), it checks the target first and writes again only when the write is proven absent.
4. Where a rule requires a person, the approval is bound to a digest of the exact values and documents, and is used once.
5. Database roles stop each process from doing more than its job; evidence is sanitized and the audit trail is append-only.

The worker's networks are internal: it can reach the applications and the database, not the internet. An optional local-model
helper exists behind an off-by-default profile; nothing needs AI to run.
