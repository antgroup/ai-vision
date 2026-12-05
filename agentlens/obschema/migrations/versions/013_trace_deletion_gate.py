"""Serialize diagnostic source publication against native trace deletion."""

import sqlalchemy as sa
from alembic import op

revision = "013"
down_revision = "012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agentlens_trace_deletion_scope",
        sa.Column("space_uuid", sa.String(64), primary_key=True),
    )
    op.create_table(
        "agentlens_trace_deletion_activity",
        sa.Column("space_uuid", sa.String(64), primary_key=True),
        sa.Column("uuid", sa.String(128), primary_key=True),
        sa.Column("agent_uuid", sa.String(64), nullable=False),
        sa.Column("phase", sa.String(16), nullable=False),
        sa.Column("lease_until", sa.DateTime(), nullable=True),
        sa.Column("manifest_digest", sa.String(64), nullable=False),
        sa.Column("affected_task_ids", sa.JSON(), nullable=True),
    )
    op.create_index(
        "idx_trace_deletion_activity",
        "agentlens_trace_deletion_activity",
        ["space_uuid", "phase", "agent_uuid"],
    )


def downgrade() -> None:
    op.drop_table("agentlens_trace_deletion_activity")
    op.drop_table("agentlens_trace_deletion_scope")
