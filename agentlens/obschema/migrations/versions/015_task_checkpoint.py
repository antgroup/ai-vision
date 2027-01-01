"""Persist deterministic Task evaluation checkpoints."""

import sqlalchemy as sa
from alembic import op

revision = "015"
down_revision = "014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agentlens_task_checkpoint",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("task_uuid", sa.String(32), nullable=False),
        sa.Column("inputs_digest", sa.String(64), nullable=False),
        sa.Column("snapshot_digest", sa.String(64), nullable=False),
        sa.Column("checkpoint_interval", sa.Integer(), nullable=False),
        sa.Column("completed_count", sa.Integer(), nullable=False),
        sa.Column("saved_records", sa.BigInteger(), nullable=False),
        sa.Column("accumulator", sa.JSON(), nullable=False),
        sa.Column("worker_uuid", sa.String(200), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("task_uuid", name="uk_task_checkpoint_task"),
    )
    op.create_index("idx_task_checkpoint_expiry", "agentlens_task_checkpoint", ["expires_at", "id"])


def downgrade() -> None:
    op.drop_table("agentlens_task_checkpoint")
