"""idempotency key identifies the business operation across executions: index, not unique (found by benchmark dry-run: second execution for the same customer failed on uq_intent_idem)"""
revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None
from alembic import op


def upgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_intent_idem")
    op.execute("CREATE INDEX ix_intent_idem ON operation_intents (tenant_id, connection, idempotency_key) WHERE idempotency_key IS NOT NULL")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_intent_idem")
    op.execute("CREATE UNIQUE INDEX uq_intent_idem ON operation_intents (tenant_id, connection, idempotency_key) WHERE idempotency_key IS NOT NULL")
