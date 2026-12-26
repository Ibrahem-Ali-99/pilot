"""The checked document bytes, so that an approver can read what they are asked to approve.

Rows are addressed by the content's SHA-256, which is what an approval binds. The worker adds, the API reads; nobody updates or deletes.

Revision ID: 0007
"""
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE approval_documents (
        tenant_id text NOT NULL REFERENCES tenants(id),
        sha256 text NOT NULL,
        content_type text NOT NULL,
        content bytea NOT NULL CHECK (octet_length(content) <= 5000000),
        created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (tenant_id, sha256))""")
    op.execute("GRANT SELECT, INSERT ON approval_documents TO pilot_worker")
    op.execute("GRANT SELECT ON approval_documents TO pilot_api, pilot_evaluator")


def downgrade() -> None:
    op.execute("DROP TABLE approval_documents")
