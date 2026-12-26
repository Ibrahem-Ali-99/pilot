"""operator-approved connector mappings: requests, versioned mappings, append-only events"""
revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None
from alembic import op

UP = [
    "ALTER TABLE api_identities ADD COLUMN can_manage_mappings boolean NOT NULL DEFAULT false",
    """CREATE TABLE mapping_requests (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id text NOT NULL REFERENCES tenants(id),
  connection text NOT NULL,
  workflow_id text NOT NULL,
  workflow_version_id uuid NOT NULL,
  step_id text NOT NULL,
  execution_id uuid,
  canonical_field text NOT NULL,
  action text NOT NULL,
  consequence text NOT NULL,
  spec jsonb NOT NULL,
  scope_fp text NOT NULL,
  candidates jsonb NOT NULL,
  reason text NOT NULL,
  evidence jsonb NOT NULL DEFAULT '{}',
  status text NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN','CONFIRMED','REJECTED')),
  created_at timestamptz NOT NULL DEFAULT now(),
  decided_at timestamptz,
  decided_by text,
  FOREIGN KEY (workflow_version_id, tenant_id) REFERENCES workflow_versions(id, tenant_id),
  UNIQUE (id, tenant_id)
)""",
    "CREATE UNIQUE INDEX uq_mapping_request_open ON mapping_requests (tenant_id, connection, workflow_version_id, step_id, canonical_field, action, scope_fp) WHERE status = 'OPEN'",
    """CREATE TABLE connector_mappings (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id text NOT NULL REFERENCES tenants(id),
  connection text NOT NULL,
  workflow_id text NOT NULL,
  workflow_version_id uuid NOT NULL,
  step_id text NOT NULL,
  canonical_field text NOT NULL,
  action text NOT NULL,
  form_fp text NOT NULL,
  descriptor jsonb NOT NULL,
  descriptor_key text NOT NULL,
  policy_version text NOT NULL,
  version int NOT NULL CHECK (version > 0),
  status text NOT NULL CHECK (status IN ('PROPOSED','ACTIVE','REJECTED','REVOKED','SUPERSEDED')),
  request_id uuid NOT NULL,
  evidence jsonb NOT NULL DEFAULT '{}',
  created_by text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  confirmed_by text,
  confirmed_at timestamptz,
  revoked_by text,
  revoked_at timestamptz,
  supersedes uuid,
  FOREIGN KEY (workflow_version_id, tenant_id) REFERENCES workflow_versions(id, tenant_id),
  FOREIGN KEY (request_id, tenant_id) REFERENCES mapping_requests(id, tenant_id),
  UNIQUE (id, tenant_id),
  CHECK (status <> 'ACTIVE' OR (confirmed_by IS NOT NULL AND confirmed_at IS NOT NULL))
)""",
    # at most one active control per field, and at most one field per control, within one form scope
    "CREATE UNIQUE INDEX uq_mapping_field ON connector_mappings (tenant_id, connection, workflow_version_id, step_id, canonical_field, action, form_fp, policy_version) WHERE status = 'ACTIVE'",
    "CREATE UNIQUE INDEX uq_mapping_control ON connector_mappings (tenant_id, connection, workflow_version_id, step_id, form_fp, descriptor_key, policy_version) WHERE status = 'ACTIVE'",
    """CREATE TABLE mapping_events (
  id bigserial PRIMARY KEY,
  tenant_id text NOT NULL,
  mapping_id uuid NOT NULL,
  event text NOT NULL CHECK (event IN ('PROPOSED','CONFIRMED','REJECTED','REVOKED','SUPERSEDED')),
  actor text NOT NULL,
  details jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (mapping_id, tenant_id) REFERENCES connector_mappings(id, tenant_id)
)""",
    "CREATE TRIGGER trg_mapping_events_append BEFORE UPDATE OR DELETE ON mapping_events FOR EACH ROW EXECUTE FUNCTION pilot_append_only()",
    """CREATE FUNCTION pilot_protect_mapping() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'mappings are never deleted'; END IF;
  IF (NEW.tenant_id, NEW.connection, NEW.workflow_version_id, NEW.step_id, NEW.canonical_field, NEW.action, NEW.form_fp, NEW.descriptor, NEW.descriptor_key, NEW.policy_version, NEW.version, NEW.request_id)
     IS DISTINCT FROM (OLD.tenant_id, OLD.connection, OLD.workflow_version_id, OLD.step_id, OLD.canonical_field, OLD.action, OLD.form_fp, OLD.descriptor, OLD.descriptor_key, OLD.policy_version, OLD.version, OLD.request_id) THEN
    RAISE EXCEPTION 'mapping content is immutable';
  END IF;
  IF NOT ((OLD.status = 'PROPOSED' AND NEW.status IN ('ACTIVE','REJECTED')) OR (OLD.status = 'ACTIVE' AND NEW.status IN ('REVOKED','SUPERSEDED'))) THEN
    RAISE EXCEPTION 'invalid mapping transition % -> %', OLD.status, NEW.status;
  END IF;
  RETURN NEW;
END $$""",
    "CREATE TRIGGER trg_mapping_protect BEFORE UPDATE OR DELETE ON connector_mappings FOR EACH ROW EXECUTE FUNCTION pilot_protect_mapping()",
    "GRANT SELECT, INSERT ON mapping_requests, connector_mappings, mapping_events TO pilot_api",
    "GRANT UPDATE (status, decided_at, decided_by) ON mapping_requests TO pilot_api",
    "GRANT UPDATE (status, confirmed_by, confirmed_at, revoked_by, revoked_at, supersedes) ON connector_mappings TO pilot_api",
    "GRANT SELECT, INSERT ON mapping_requests TO pilot_worker",
    "GRANT SELECT ON connector_mappings TO pilot_worker",
    "GRANT SELECT ON mapping_requests, connector_mappings, mapping_events TO pilot_evaluator",
    "GRANT USAGE ON SEQUENCE mapping_events_id_seq TO pilot_api",
]


def upgrade() -> None:
    for stmt in UP: op.execute(stmt)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS mapping_events, connector_mappings, mapping_requests CASCADE")
    op.execute("DROP FUNCTION IF EXISTS pilot_protect_mapping()")
    op.execute("ALTER TABLE api_identities DROP COLUMN IF EXISTS can_manage_mappings")
