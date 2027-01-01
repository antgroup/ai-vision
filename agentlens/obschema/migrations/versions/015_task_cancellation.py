"""Record cooperative Task cancellation and unbounded Judge usage."""

import sqlalchemy as sa
from alembic import op

revision = "015"
down_revision = "014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agentlens_task", sa.Column("cancel_requested_at", sa.DateTime(), nullable=True))
    op.add_column("agentlens_task", sa.Column("judge_usage", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("agentlens_task", "judge_usage")
    op.drop_column("agentlens_task", "cancel_requested_at")
