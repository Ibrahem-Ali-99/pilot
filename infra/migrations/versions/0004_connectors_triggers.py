"""Phase 3: managed connections (connector, status, version), approved destinations / credential references, triggers and trigger events."""
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

UP = [
    "ALTER TABLE connections ADD COLUMN connector text NOT NULL DEFAULT 'unassigned'",
    "ALTER TABLE connections ADD COLUMN status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','disabled'))",
    "ALTER TABLE connections ADD COLUMN version int NOT NULL DEFAULT 1 CHECK (version > 0)",
    "ALTER TABLE connections ADD COLUMN updated_at timestamptz NOT NULL DEFAULT now()",
    "UPDATE connections SET connector = 'sandbox_crm@1' WHERE name = 'crm' AND kind = 'api'",
    "UPDATE connections SET connector = 'legacy_portal@1' WHERE name = 'portal' AND kind = 'browser'",
    """UPDATE connections SET secret_refs = '{"username": "PORTAL_USER", "password": "PORTAL_PASSWORD"}' WHERE connector = 'legacy_portal@1' AND secret_refs = '{}'""",
    "ALTER TABLE api_identities ADD COLUMN can_manage_integrations boolean NOT NULL DEFAULT false",
    # deployment policy, written only by the owner role: which destinations and which secret names a tenant may reference
    "CREATE TABLE approved_origins (tenant_id text NOT NULL REFERENCES tenants(id), origin text NOT NULL CHECK (origin ~ '^https?://[^/]+$'), PRIMARY KEY (tenant_id, origin))",
    "CREATE TABLE secret_grants (tenant_id text NOT NULL REFERENCES tenants(id), name text NOT NULL, PRIMARY KEY (tenant_id, name))",
    "INSERT INTO approved_origins SELECT DISTINCT tenant_id, base_origin FROM connections",
    "INSERT INTO secret_grants SELECT DISTINCT c.tenant_id, e.value FROM connections c, jsonb_each_text(c.secret_refs) e",
    """CREATE TABLE connection_events (
  id bigserial PRIMARY KEY, tenant_id text NOT NULL REFERENCES tenants(id), connection text NOT NULL, version int NOT NULL,
  event text NOT NULL CHECK (event IN ('CREATED','UPDATED','DISABLED','ENABLED','TEST_REQUESTED')), actor text NOT NULL, details jsonb NOT NULL DEFAULT '{}', created_at timestamptz NOT NULL DEFAULT now())""",
    "CREATE TRIGGER trg_connection_events_append BEFORE UPDATE OR DELETE ON connection_events FOR EACH ROW EXECUTE FUNCTION pilot_append_only()",
    """CREATE TABLE connection_checks (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id text NOT NULL REFERENCES tenants(id), connection text NOT NULL, version int NOT NULL,
  status text NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING','OK','FAILED')), diagnostic text, requested_by text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz)""",
    "ALTER TABLE executions ADD COLUMN connection_pins jsonb NOT NULL DEFAULT '{}'",
    "ALTER TABLE executions ADD COLUMN trigger_source text NOT NULL DEFAULT 'manual' CHECK (trigger_source IN ('manual','schedule','webhook'))",
    "ALTER TABLE executions ADD COLUMN trigger_id uuid",
    "ALTER TABLE executions ADD COLUMN first_claimed_at timestamptz",
    """CREATE FUNCTION pilot_first_claim() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.first_claimed_at IS NULL AND NEW.claim_count > 0 THEN NEW.first_claimed_at := now(); END IF;
  RETURN NEW;
END $$""",
    "CREATE TRIGGER trg_execution_first_claim BEFORE UPDATE ON executions FOR EACH ROW EXECUTE FUNCTION pilot_first_claim()",
    """CREATE TABLE triggers (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id text NOT NULL REFERENCES tenants(id), name text NOT NULL,
  kind text NOT NULL CHECK (kind IN ('manual','schedule','webhook')), workflow_id text NOT NULL, workflow_version int,
  version int NOT NULL DEFAULT 1, enabled boolean NOT NULL DEFAULT true, config jsonb NOT NULL, next_run_at timestamptz, anchor_at timestamptz NOT NULL DEFAULT now(),
  created_by text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, name), UNIQUE (id, tenant_id))""",
    "CREATE INDEX ix_triggers_due ON triggers (next_run_at) WHERE enabled AND kind = 'schedule'",
    """CREATE TABLE trigger_events (
  id bigserial PRIMARY KEY, tenant_id text NOT NULL, trigger_id uuid NOT NULL, trigger_version int NOT NULL, event_id text NOT NULL,
  status text NOT NULL CHECK (status IN ('accepted','skipped_overlap','skipped_missed','rejected')), execution_id uuid, payload_fingerprint text NOT NULL DEFAULT '',
  detail text, created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (trigger_id, event_id), FOREIGN KEY (trigger_id, tenant_id) REFERENCES triggers(id, tenant_id))""",
    "GRANT SELECT ON approved_origins, secret_grants TO pilot_api, pilot_worker, pilot_evaluator",
    "GRANT UPDATE (base_origin, allowed_methods, secret_refs, status, version, updated_at) ON connections TO pilot_api",
    "GRANT SELECT, INSERT ON connection_events, connection_checks, triggers, trigger_events TO pilot_api",
    "GRANT UPDATE (workflow_version, version, enabled, config, next_run_at, anchor_at, updated_at) ON triggers TO pilot_api",
    "GRANT UPDATE (trigger_source, trigger_id) ON executions TO pilot_api",
    "GRANT SELECT ON connection_checks TO pilot_worker",
    "GRANT UPDATE (status, diagnostic, finished_at) ON connection_checks TO pilot_worker",
    "GRANT SELECT ON connection_events, connection_checks, triggers, trigger_events TO pilot_evaluator",
    "GRANT USAGE ON SEQUENCE connection_events_id_seq, trigger_events_id_seq TO pilot_api",
]


def upgrade() -> None:
    for stmt in UP: op.execute(stmt)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_execution_first_claim ON executions")
    op.execute("DROP FUNCTION IF EXISTS pilot_first_claim()")
    op.execute("DROP TABLE IF EXISTS trigger_events, triggers, connection_checks, connection_events, secret_grants, approved_origins CASCADE")
    for col in ("connection_pins", "trigger_source", "trigger_id", "first_claimed_at"): op.execute(f"ALTER TABLE executions DROP COLUMN IF EXISTS {col}")
    for col in ("connector", "status", "version", "updated_at"): op.execute(f"ALTER TABLE connections DROP COLUMN IF EXISTS {col}")
    op.execute("ALTER TABLE api_identities DROP COLUMN IF EXISTS can_manage_integrations")
