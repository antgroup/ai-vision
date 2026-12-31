"""Preserve checkpoint attempt provenance for completed explicit evaluations."""

import sqlalchemy as sa
from alembic import op

revision = "016"
down_revision = "015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agentlens_task", sa.Column("verified_prefix_attempts", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("agentlens_task", "verified_prefix_attempts")
