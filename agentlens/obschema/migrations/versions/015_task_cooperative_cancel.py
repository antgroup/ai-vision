"""Track cooperative cancellation and model usage of running Tasks."""

import sqlalchemy as sa
from alembic import op

revision = "015"
down_revision = "014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agentlens_task", sa.Column("cancel_requested_at", sa.DateTime(), nullable=True))
    op.add_column(
        "agentlens_task", sa.Column("cancel_acknowledged_at", sa.DateTime(), nullable=True)
    )
    op.add_column("agentlens_task", sa.Column("usage_summary", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("agentlens_task", "usage_summary")
    op.drop_column("agentlens_task", "cancel_acknowledged_at")
    op.drop_column("agentlens_task", "cancel_requested_at")
