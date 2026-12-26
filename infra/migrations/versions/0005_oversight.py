"""Phase 4: users / sessions / roles, durable approvals, approval policies, exceptions and audit trail."""
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

ROLES = "ARRAY['administrator','designer','operator','approver','auditor','integration']"

UP = [
    # ---- identities ----------------------------------------------------------------------------------------------
    f"""CREATE TABLE users (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id text NOT NULL REFERENCES tenants(id),
  username text NOT NULL CHECK (username ~ '^[a-z][a-z0-9_.-]{{1,47}}$'), password_hash text NOT NULL,
  roles text[] NOT NULL DEFAULT '{{}}' CHECK (roles <@ {ROLES}),
  disabled_at timestamptz, failed_logins int NOT NULL DEFAULT 0, locked_until timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(), UNIQUE (tenant_id, username), UNIQUE (id, tenant_id))""",
    """CREATE TABLE sessions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id text NOT NULL, user_id uuid NOT NULL, token_sha256 text NOT NULL UNIQUE,
  created_at timestamptz NOT NULL DEFAULT now(), last_seen_at timestamptz NOT NULL DEFAULT now(), expires_at timestamptz NOT NULL, revoked_at timestamptz,
  FOREIGN KEY (user_id, tenant_id) REFERENCES users(id, tenant_id))""",
    "CREATE INDEX ix_sessions_user ON sessions (user_id) WHERE revoked_at IS NULL",
    # existing development keys keep submit / publish rights and now expire; new keys must be given roles explicitly
    f"ALTER TABLE api_identities ADD COLUMN roles text[] NOT NULL DEFAULT '{{}}' CHECK (roles <@ {ROLES})",
    "UPDATE api_identities SET roles = ARRAY['operator','designer'] WHERE NOT can_manage_mappings AND NOT can_manage_integrations",
    "ALTER TABLE api_identities ADD COLUMN expires_at timestamptz NOT NULL DEFAULT now() + interval '90 days'",
    "ALTER TABLE api_identities ADD COLUMN revoked_at timestamptz",
    "ALTER TABLE executions ADD COLUMN submitted_by text NOT NULL DEFAULT ''",
    "ALTER TABLE secret_grants ADD COLUMN revoked_at timestamptz",
    # ---- approvals -----------------------------------------------------------------------------------------------
    """CREATE TABLE approval_policies (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id text NOT NULL REFERENCES tenants(id), name text NOT NULL,
  workflow_id text NOT NULL, step_id text NOT NULL, version int NOT NULL DEFAULT 1, enabled boolean NOT NULL DEFAULT true,
  rule jsonb NOT NULL, updated_by text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, name))""",
    """CREATE TABLE approvals (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id text NOT NULL REFERENCES tenants(id), execution_id uuid NOT NULL,
  workflow_id text NOT NULL, workflow_version_id uuid NOT NULL, step_id text NOT NULL, intent_id uuid NOT NULL,
  connection text NOT NULL, connector text NOT NULL, connection_version int NOT NULL, business_key text NOT NULL,
  operation text NOT NULL, payload jsonb NOT NULL, mappings jsonb NOT NULL DEFAULT '[]', risk text NOT NULL, policy jsonb NOT NULL,
  requires_distinct boolean NOT NULL DEFAULT false, initiator text NOT NULL, digest text NOT NULL,
  status text NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING','APPROVED','REJECTED','EXPIRED','REVOKED','CONSUMED','SUPERSEDED')),
  created_at timestamptz NOT NULL DEFAULT now(), expires_at timestamptz NOT NULL,
  decided_by uuid, decided_by_name text, decided_at timestamptz, reason text, consumed_at timestamptz,
  FOREIGN KEY (execution_id, tenant_id) REFERENCES executions(id, tenant_id),
  FOREIGN KEY (intent_id, tenant_id) REFERENCES operation_intents(id, tenant_id))""",
    "CREATE UNIQUE INDEX uq_approval_live ON approvals (execution_id, step_id) WHERE status IN ('PENDING','APPROVED')",
    "CREATE INDEX ix_approval_inbox ON approvals (tenant_id, status, created_at)",
    # state machine and immutability, enforced below the application
    """CREATE FUNCTION pilot_approval_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'approvals cannot be deleted'; END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'PENDING' OR NEW.decided_by IS NOT NULL THEN RAISE EXCEPTION 'approval must start PENDING'; END IF;
    RETURN NEW;
  END IF;
  IF ROW(NEW.tenant_id, NEW.execution_id, NEW.step_id, NEW.intent_id, NEW.digest, NEW.payload, NEW.mappings, NEW.policy, NEW.initiator, NEW.requires_distinct, NEW.expires_at)
     IS DISTINCT FROM ROW(OLD.tenant_id, OLD.execution_id, OLD.step_id, OLD.intent_id, OLD.digest, OLD.payload, OLD.mappings, OLD.policy, OLD.initiator, OLD.requires_distinct, OLD.expires_at)
  THEN RAISE EXCEPTION 'approval content is immutable'; END IF;
  IF NOT ((OLD.status = 'PENDING' AND NEW.status IN ('APPROVED','REJECTED','EXPIRED','REVOKED','SUPERSEDED'))
       OR (OLD.status = 'APPROVED' AND NEW.status IN ('CONSUMED','EXPIRED','REVOKED','SUPERSEDED')))
  THEN RAISE EXCEPTION 'invalid approval transition % -> %', OLD.status, NEW.status; END IF;
  IF current_user = 'pilot_worker' AND NEW.status IN ('APPROVED','REJECTED','REVOKED') THEN RAISE EXCEPTION 'a worker cannot decide approvals'; END IF;
  IF current_user = 'pilot_api' AND NEW.status = 'CONSUMED' THEN RAISE EXCEPTION 'only the executor consumes approvals'; END IF;
  RETURN NEW;
END $$""",
    "CREATE TRIGGER trg_approval_guard BEFORE INSERT OR UPDATE OR DELETE ON approvals FOR EACH ROW EXECUTE FUNCTION pilot_approval_guard()",
    # ---- exceptions ----------------------------------------------------------------------------------------------
    """CREATE TABLE exceptions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id text NOT NULL REFERENCES tenants(id), execution_id uuid NOT NULL,
  workflow_id text NOT NULL, step_id text, category text NOT NULL, business_key text NOT NULL,
  completed jsonb NOT NULL DEFAULT '[]', pending jsonb NOT NULL DEFAULT '[]', uncertain jsonb NOT NULL DEFAULT '[]', evidence jsonb NOT NULL DEFAULT '{}',
  options text[] NOT NULL DEFAULT '{}', status text NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN','ESCALATED','RESOLVED','CLOSED_UNRESOLVED')),
  followup_execution_id uuid, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (execution_id), UNIQUE (id, tenant_id), FOREIGN KEY (execution_id, tenant_id) REFERENCES executions(id, tenant_id))""",
    """CREATE TABLE exception_events (
  id bigserial PRIMARY KEY, tenant_id text NOT NULL, exception_id uuid NOT NULL, event text NOT NULL, actor text NOT NULL,
  details jsonb NOT NULL DEFAULT '{}', created_at timestamptz NOT NULL DEFAULT now(), FOREIGN KEY (exception_id, tenant_id) REFERENCES exceptions(id, tenant_id))""",
    """CREATE TABLE exception_checks (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id text NOT NULL, exception_id uuid NOT NULL,
  status text NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING','DONE','FAILED')), result jsonb, requested_by text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz, FOREIGN KEY (exception_id, tenant_id) REFERENCES exceptions(id, tenant_id))""",
    # ---- audit ---------------------------------------------------------------------------------------------------
    """CREATE TABLE audit_events (
  id bigserial PRIMARY KEY, tenant_id text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), actor text NOT NULL,
  action text NOT NULL, resource_type text NOT NULL, resource_id text NOT NULL, details jsonb NOT NULL DEFAULT '{}', db_role text NOT NULL DEFAULT current_user)""",
    "CREATE INDEX ix_audit_tenant ON audit_events (tenant_id, id)",
    "CREATE TRIGGER trg_audit_append BEFORE UPDATE OR DELETE ON audit_events FOR EACH ROW EXECUTE FUNCTION pilot_append_only()",
    "CREATE TRIGGER trg_exception_events_append BEFORE UPDATE OR DELETE ON exception_events FOR EACH ROW EXECUTE FUNCTION pilot_append_only()",
    # business tables write their own audit rows, whatever code path changed them
    """CREATE FUNCTION pilot_audit_row() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE n jsonb := to_jsonb(NEW); o jsonb; act text := nullif(current_setting('pilot.actor', true), ''); what text;
BEGIN
  IF TG_OP = 'UPDATE' THEN o := to_jsonb(OLD); END IF;
  IF TG_TABLE_NAME = 'approvals' THEN
    IF TG_OP = 'UPDATE' AND o->>'status' = n->>'status' THEN RETURN NEW; END IF;
    what := 'approval.' || lower(n->>'status');
  ELSIF TG_TABLE_NAME = 'exceptions' THEN
    IF TG_OP = 'UPDATE' AND o->>'status' = n->>'status' THEN RETURN NEW; END IF;
    what := 'exception.' || lower(n->>'status');
  ELSIF TG_TABLE_NAME = 'connector_mappings' THEN
    IF TG_OP = 'UPDATE' AND o->>'status' = n->>'status' THEN RETURN NEW; END IF;
    what := 'mapping.' || lower(n->>'status');
  ELSIF TG_TABLE_NAME = 'connection_events' THEN what := 'connection.' || lower(n->>'event');
  ELSIF TG_TABLE_NAME = 'approval_policies' THEN what := 'policy.' || lower(TG_OP);
  ELSIF TG_TABLE_NAME = 'users' THEN
    IF TG_OP = 'UPDATE' AND o->'roles' = n->'roles' AND o->'disabled_at' = n->'disabled_at' THEN RETURN NEW; END IF;
    what := CASE WHEN TG_OP = 'INSERT' THEN 'user.created' ELSE 'user.roles_or_status_changed' END;
  ELSIF TG_TABLE_NAME = 'workflow_versions' THEN
    IF n->>'status' <> 'published' THEN RETURN NEW; END IF;
    what := 'workflow.published';
  ELSIF TG_TABLE_NAME = 'executions' THEN
    IF n->>'state' NOT IN ('SUCCEEDED','FAILED','CANCELLED','RECONCILIATION_REQUIRED') OR o->>'state' = n->>'state' THEN
      IF NOT (o->>'state' = 'AWAITING_APPROVAL' AND n->>'state' = 'RUNNING') THEN RETURN NEW; END IF;
      what := 'execution.resumed_after_approval';
    ELSE what := 'execution.final_' || lower(n->>'state'); END IF;
  END IF;
  INSERT INTO audit_events (tenant_id, actor, action, resource_type, resource_id, details, db_role)
  VALUES (n->>'tenant_id', coalesce(act, session_user), what, TG_TABLE_NAME, coalesce(n->>'id', ''),
          jsonb_strip_nulls(jsonb_build_object('execution_id', n->'execution_id', 'step_id', n->'step_id', 'roles', n->'roles', 'error_category', n->'error_category')), session_user);
  RETURN NEW;
END $$""",
    *[f"CREATE TRIGGER trg_audit_{t} AFTER INSERT OR UPDATE ON {t} FOR EACH ROW EXECUTE FUNCTION pilot_audit_row()"
      for t in ("approvals", "exceptions", "connector_mappings", "approval_policies", "users", "workflow_versions", "executions")],
    "CREATE TRIGGER trg_audit_connection_events AFTER INSERT ON connection_events FOR EACH ROW EXECUTE FUNCTION pilot_audit_row()",
    # ---- least privilege -----------------------------------------------------------------------------------------
    "GRANT SELECT, INSERT ON users, sessions, approval_policies, exceptions, exception_events, exception_checks, audit_events TO pilot_api",
    "GRANT UPDATE (password_hash, roles, disabled_at, failed_logins, locked_until) ON users TO pilot_api",
    "GRANT UPDATE (last_seen_at, revoked_at) ON sessions TO pilot_api",
    "GRANT UPDATE (revoked_at) ON api_identities TO pilot_api",
    "GRANT UPDATE (revoked_at) ON secret_grants TO pilot_api",
    "GRANT UPDATE (name, rule, version, enabled, updated_by, updated_at) ON approval_policies TO pilot_api",
    "GRANT UPDATE (step_id, category, completed, pending, uncertain, evidence, options, status, followup_execution_id, updated_at) ON exceptions TO pilot_api",
    "GRANT SELECT ON approvals TO pilot_api",
    "GRANT UPDATE (status, decided_by, decided_by_name, decided_at, reason) ON approvals TO pilot_api",
    "GRANT UPDATE (deadline_at, error_category, error_message) ON executions TO pilot_api",
    "GRANT SELECT, INSERT ON approvals TO pilot_worker",
    "GRANT UPDATE (status, consumed_at) ON approvals TO pilot_worker",
    "GRANT SELECT (id, tenant_id, roles, disabled_at) ON users TO pilot_worker",
    "GRANT SELECT ON approval_policies, exceptions, exception_checks TO pilot_worker",
    "GRANT UPDATE (status, result, finished_at) ON exception_checks TO pilot_worker",
    "GRANT SELECT ON approvals, approval_policies, exceptions, exception_events, exception_checks, audit_events TO pilot_evaluator",
    "GRANT USAGE ON SEQUENCE audit_events_id_seq, exception_events_id_seq TO pilot_api",
]


def upgrade() -> None:
    for stmt in UP: op.execute(stmt)


def downgrade() -> None:
    for t in ("approvals", "exceptions", "connector_mappings", "approval_policies", "users", "workflow_versions", "executions", "connection_events"):
        op.execute(f"DROP TRIGGER IF EXISTS trg_audit_{t} ON {t}")
    op.execute("DROP TABLE IF EXISTS audit_events, exception_checks, exception_events, exceptions, approvals, approval_policies, sessions, users CASCADE")
    op.execute("DROP FUNCTION IF EXISTS pilot_audit_row(), pilot_approval_guard()")
    for col in ("roles", "expires_at", "revoked_at"): op.execute(f"ALTER TABLE api_identities DROP COLUMN IF EXISTS {col}")
    op.execute("ALTER TABLE executions DROP COLUMN IF EXISTS submitted_by")
    op.execute("ALTER TABLE secret_grants DROP COLUMN IF EXISTS revoked_at")
