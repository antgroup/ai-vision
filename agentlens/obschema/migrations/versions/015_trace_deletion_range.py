"""Add optional bounded activity scopes for native Trace admission."""

import sqlalchemy as sa
from alembic import op

revision = "015"
down_revision = "014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agentlens_trace_deletion_range",
        sa.Column("space_uuid", sa.String(64), primary_key=True),
        sa.Column("activity_uuid", sa.String(128), primary_key=True),
        sa.Column("trace_ids", sa.Text(), nullable=False),
        sa.Column("binding_digest", sa.String(64), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("agentlens_trace_deletion_range")
