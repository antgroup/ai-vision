"""Retain one private Rule evaluation checkpoint on the owning Task."""

import sqlalchemy as sa
from alembic import op

revision = "015_eval_checkpoint"
down_revision = "014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agentlens_task", sa.Column("evaluation_checkpoint", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("agentlens_task", "evaluation_checkpoint")
