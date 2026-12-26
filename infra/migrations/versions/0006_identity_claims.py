"""One real-world identity (for suppliers: the tax number) belongs to one business key per tenant and workflow."""
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

UP = [
    """CREATE TABLE identity_claims (
        tenant_id text NOT NULL,
        workflow_id text NOT NULL,
        identity_key text NOT NULL,
        business_key text NOT NULL,
        claimed_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (tenant_id, workflow_id, identity_key))""",
    "GRANT SELECT, INSERT ON identity_claims TO pilot_worker",
    "GRANT UPDATE (business_key, claimed_at) ON identity_claims TO pilot_worker",
]


def upgrade() -> None:
    for stmt in UP: op.execute(stmt)


def downgrade() -> None:
    op.execute("DROP TABLE identity_claims")
