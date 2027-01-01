"""Keep a single optional live snapshot per Task."""

import sqlalchemy as sa
from alembic import op

revision = "015_live_progress"
down_revision = "014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agentlens_task", sa.Column("progress", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("agentlens_task", "progress")
