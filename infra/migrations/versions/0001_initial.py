"""initial PILOT Phase 1 schema"""
revision = "0001"
down_revision = None
branch_labels = None
depends_on = None
from alembic import op

UP = r"""
CREATE TABLE tenants (
  id text PRIMARY KEY CHECK (id ~ '^[a-z][a-z0-9_-]{1,40}$'),
  name text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE api_identities (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id text NOT NULL REFERENCES tenants(id),
  name text NOT NULL,
  key_sha256 text NOT NULL UNIQUE,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, name)
);
CREATE TABLE connections (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id text NOT NULL REFERENCES tenants(id),
  name text NOT NULL CHECK (name ~ '^[a-z][a-z0-9_]{0,47}$'),
  kind text NOT NULL CHECK (kind IN ('api','browser')),
  base_origin text NOT NULL CHECK (base_origin ~ '^https?://[^/]+$'),
  allowed_methods text[] NOT NULL DEFAULT ARRAY['GET'],
  secret_refs jsonb NOT NULL DEFAULT '{}',          -- NAMES of secrets only, never values
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, name)
);
CREATE TABLE workflow_definitions (
  tenant_id text NOT NULL REFERENCES tenants(id),
  workflow_id text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, workflow_id)
);
CREATE TABLE workflow_versions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id text NOT NULL,
  workflow_id text NOT NULL,
  version int NOT NULL CHECK (version > 0),
  status text NOT NULL CHECK (status IN ('draft','published')),
  definition jsonb NOT NULL,
  content_hash text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  published_at timestamptz,
  FOREIGN KEY (tenant_id, workflow_id) REFERENCES workflow_definitions(tenant_id, workflow_id),
  UNIQUE (tenant_id, workflow_id, version),
  UNIQUE (id, tenant_id),
  CHECK ((status = 'published') = (published_at IS NOT NULL))
);
-- published versions are immutable: no UPDATE of anything but nothing, no DELETE
CREATE FUNCTION pilot_protect_published() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status = 'published' THEN RAISE EXCEPTION 'published workflow version is immutable'; END IF;
    RETURN OLD;
  END IF;
  IF OLD.status = 'published' THEN RAISE EXCEPTION 'published workflow version is immutable'; END IF;
  IF NEW.id <> OLD.id OR NEW.tenant_id <> OLD.tenant_id OR NEW.workflow_id <> OLD.workflow_id OR NEW.version <> OLD.version THEN
    RAISE EXCEPTION 'workflow version identity is immutable';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER trg_wv_protect BEFORE UPDATE OR DELETE ON workflow_versions FOR EACH ROW EXECUTE FUNCTION pilot_protect_published();

CREATE TABLE executions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id text NOT NULL,
  workflow_id text NOT NULL,
  workflow_version_id uuid NOT NULL,
  state text NOT NULL CHECK (state IN ('PENDING','RUNNING','AWAITING_APPROVAL','RETRY_WAIT','RECONCILIATION_REQUIRED','SUCCEEDED','FAILED','CANCELLED')),
  input jsonb NOT NULL,
  input_fingerprint text NOT NULL,
  idempotency_key text NOT NULL,
  business_key text NOT NULL,
  output jsonb,
  error_category text,
  error_message text,
  fencing_token bigint NOT NULL DEFAULT 0,
  lease_owner text,
  lease_expires_at timestamptz,
  next_run_at timestamptz NOT NULL DEFAULT now(),
  claim_count int NOT NULL DEFAULT 0,
  cancel_requested boolean NOT NULL DEFAULT false,
  deadline_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  started_at timestamptz,
  finished_at timestamptz,
  FOREIGN KEY (workflow_version_id, tenant_id) REFERENCES workflow_versions(id, tenant_id),
  UNIQUE (tenant_id, idempotency_key),
  UNIQUE (id, tenant_id),
  CHECK ((state = 'RUNNING') = (lease_owner IS NOT NULL) OR state IN ('SUCCEEDED','FAILED','CANCELLED') OR true)
);
-- Same logical business object can have at most ONE live (non-pending, non-terminal) execution.
CREATE UNIQUE INDEX uq_exec_business_holder ON executions (tenant_id, workflow_id, business_key)
  WHERE state IN ('RUNNING','RETRY_WAIT','AWAITING_APPROVAL','RECONCILIATION_REQUIRED');
CREATE INDEX ix_exec_claim ON executions (next_run_at, created_at) WHERE state IN ('PENDING','RETRY_WAIT');
CREATE INDEX ix_exec_lease ON executions (lease_expires_at) WHERE state = 'RUNNING';
CREATE INDEX ix_exec_tenant_list ON executions (tenant_id, created_at DESC);
CREATE INDEX ix_exec_nonterminal ON executions (tenant_id, state) WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELLED');
CREATE INDEX ix_exec_business ON executions (tenant_id, workflow_id, business_key);

CREATE TABLE step_executions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id text NOT NULL,
  execution_id uuid NOT NULL,
  step_id text NOT NULL,
  state text NOT NULL CHECK (state IN ('PENDING','RUNNING','SUCCEEDED','SKIPPED','FAILED','UNCERTAIN')),
  output jsonb,
  attempt_count int NOT NULL DEFAULT 0,
  retry_not_before timestamptz,
  error_category text,
  updated_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (execution_id, tenant_id) REFERENCES executions(id, tenant_id),
  UNIQUE (execution_id, step_id),
  UNIQUE (id, tenant_id)
);
CREATE TABLE step_attempts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id text NOT NULL,
  execution_id uuid NOT NULL,
  step_id text NOT NULL,
  attempt_no int NOT NULL CHECK (attempt_no > 0),
  fencing_token bigint NOT NULL,
  worker_id text NOT NULL,
  state text NOT NULL CHECK (state IN ('RUNNING','SUCCEEDED','FAILED','UNCERTAIN','ABANDONED')),
  error_category text,
  error_message text,
  started_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  FOREIGN KEY (execution_id, tenant_id) REFERENCES executions(id, tenant_id),
  UNIQUE (execution_id, step_id, attempt_no),
  UNIQUE (id, tenant_id)
);
CREATE INDEX ix_attempts_exec ON step_attempts (execution_id, started_at);
CREATE TABLE worker_leases (
  worker_id text PRIMARY KEY,
  status text NOT NULL CHECK (status IN ('ACTIVE','STOPPED')),
  info jsonb NOT NULL DEFAULT '{}',
  started_at timestamptz NOT NULL DEFAULT now(),
  heartbeat_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE execution_events (
  id bigserial PRIMARY KEY,
  tenant_id text NOT NULL,
  execution_id uuid NOT NULL,
  seq int NOT NULL,
  workflow_version_id uuid NOT NULL,
  event_type text NOT NULL,
  step_id text,
  attempt_id uuid,
  worker_id text,
  from_state text,
  to_state text,
  details jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (execution_id, tenant_id) REFERENCES executions(id, tenant_id),
  UNIQUE (execution_id, seq)
);
CREATE INDEX ix_events_exec ON execution_events (execution_id, seq);
CREATE INDEX ix_events_tenant ON execution_events (tenant_id, created_at);
CREATE TABLE evidence (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id text NOT NULL,
  execution_id uuid NOT NULL,
  step_id text,
  attempt_id uuid,
  kind text NOT NULL CHECK (kind IN ('observation','verification','error','screenshot','trace')),
  summary jsonb NOT NULL DEFAULT '{}',
  sensitivity text NOT NULL DEFAULT 'sanitized' CHECK (sensitivity IN ('sanitized','restricted')),
  artifact_path text,
  sha256 text,
  size_bytes bigint,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  FOREIGN KEY (execution_id, tenant_id) REFERENCES executions(id, tenant_id)
);
CREATE INDEX ix_evidence_exec ON evidence (execution_id, created_at);
CREATE TABLE operation_intents (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id text NOT NULL,
  execution_id uuid NOT NULL,
  step_id text NOT NULL,
  business_key text NOT NULL,
  connection text NOT NULL,
  mutation text NOT NULL,
  input_fingerprint text NOT NULL,
  idempotency_key text,
  state text NOT NULL CHECK (state IN ('PLANNED','IN_FLIGHT','NOT_EXECUTED','COMMITTED_VERIFIED','UNCERTAIN','REJECTED')),
  verification jsonb,
  attempt_ids uuid[] NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (execution_id, tenant_id) REFERENCES executions(id, tenant_id),
  UNIQUE (execution_id, step_id),
  UNIQUE (id, tenant_id)
);
CREATE UNIQUE INDEX uq_intent_idem ON operation_intents (tenant_id, connection, idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE INDEX ix_intent_open ON operation_intents (tenant_id, state) WHERE state IN ('IN_FLIGHT','UNCERTAIN');
CREATE TABLE reconciliation_records (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id text NOT NULL,
  intent_id uuid NOT NULL,
  execution_id uuid NOT NULL,
  seq int NOT NULL,
  determination text NOT NULL CHECK (determination IN ('COMMITTED','ABSENT','INDETERMINATE','CONFLICT')),
  details jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (intent_id, tenant_id) REFERENCES operation_intents(id, tenant_id),
  UNIQUE (intent_id, seq)
);
-- append-only evidence of what happened
CREATE FUNCTION pilot_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION '% is append-only', TG_TABLE_NAME; END $$;
CREATE TRIGGER trg_events_append BEFORE UPDATE OR DELETE ON execution_events FOR EACH ROW EXECUTE FUNCTION pilot_append_only();
CREATE TRIGGER trg_recon_append BEFORE UPDATE OR DELETE ON reconciliation_records FOR EACH ROW EXECUTE FUNCTION pilot_append_only();

-- Least privilege. Roles are created by infra/compose/initdb (cluster level).
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO pilot_api, pilot_worker, pilot_evaluator;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO pilot_evaluator;
GRANT SELECT, INSERT ON tenants, connections, workflow_definitions, workflow_versions, api_identities TO pilot_api;
GRANT UPDATE (status, published_at) ON workflow_versions TO pilot_api;
GRANT SELECT, INSERT ON executions, execution_events TO pilot_api;
GRANT UPDATE (cancel_requested, state, finished_at, updated_at, next_run_at) ON executions TO pilot_api;
GRANT SELECT ON step_executions, step_attempts, worker_leases, evidence, operation_intents, reconciliation_records TO pilot_api;
GRANT SELECT ON executions, workflow_versions, connections, workflow_definitions, tenants TO pilot_worker;
GRANT UPDATE ON executions TO pilot_worker;
GRANT SELECT, INSERT, UPDATE ON step_executions, step_attempts, worker_leases, operation_intents TO pilot_worker;
GRANT SELECT, INSERT ON execution_events, evidence, reconciliation_records TO pilot_worker;
GRANT USAGE ON SEQUENCE execution_events_id_seq TO pilot_api, pilot_worker;
"""

DOWN = r"""
DROP TABLE IF EXISTS reconciliation_records, operation_intents, evidence, execution_events, worker_leases, step_attempts, step_executions,
  executions, workflow_versions, workflow_definitions, connections, api_identities, tenants CASCADE;
DROP FUNCTION IF EXISTS pilot_protect_published(), pilot_append_only();
"""

def upgrade() -> None:
    for stmt in _split(UP): op.execute(stmt)

def downgrade() -> None:
    for stmt in _split(DOWN): op.execute(stmt)

def _split(sql: str):
    # statements separated by ';' at line end; plpgsql bodies delimited by $$ are kept intact
    out, buf, in_dollar = [], [], False
    for line in sql.splitlines():
        buf.append(line)
        if line.count("$$") % 2 == 1: in_dollar = not in_dollar
        if not in_dollar and line.rstrip().endswith(";"):
            s = "\n".join(l for l in buf if not l.lstrip().startswith("--")).strip()
            if s: out.append(s)
            buf = []
    tail = "\n".join(buf).strip()
    if tail: out.append(tail)
    return out
