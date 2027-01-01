"""Add fenced deterministic evaluation checkpoints."""

import sqlalchemy as sa
from alembic import op

revision = "015"
down_revision = "014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agentlens_task_checkpoint",
        sa.Column("task_uuid", sa.String(64), primary_key=True),
        sa.Column("worker", sa.String(200), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("input_digest", sa.String(64), nullable=False),
        sa.Column("config_digest", sa.String(64), nullable=False),
        sa.Column("batch_size", sa.Integer(), nullable=False),
        sa.Column("total_inputs", sa.Integer(), nullable=False),
        sa.Column("completed_count", sa.Integer(), nullable=False),
        sa.Column("saved_records", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("state", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("gmt_create", sa.DateTime(), nullable=False),
        sa.Column("gmt_modified", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "idx_task_checkpoint_expires_at",
        "agentlens_task_checkpoint",
        ["expires_at", "task_uuid"],
    )


def downgrade() -> None:
    op.drop_table("agentlens_task_checkpoint")
