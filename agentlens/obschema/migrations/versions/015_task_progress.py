"""Add live progress snapshots for running Task attempts."""

import sqlalchemy as sa
from alembic import op

revision = "015"
down_revision = "014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agentlens_task", sa.Column("progress_json", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("agentlens_task", "progress_json")
