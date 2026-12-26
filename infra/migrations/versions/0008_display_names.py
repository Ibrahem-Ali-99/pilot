"""A person's display name, shown in the interface and recorded with their decisions. The sign-in name is unchanged.

Revision ID: 0008
"""
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE users ADD COLUMN display_name text CHECK (char_length(display_name) BETWEEN 1 AND 80)")


def downgrade() -> None:
    op.execute("ALTER TABLE users DROP COLUMN display_name")
