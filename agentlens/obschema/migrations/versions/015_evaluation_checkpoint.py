"""Add resumable progress for deterministic evaluations without rewriting Tasks.

Revision ID: 015
Revises: 014
"""

import sqlalchemy as sa
from alembic import op

revision = "015"
down_revision = "014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agentlens_task", sa.Column("evaluation_checkpoint", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("agentlens_task", "evaluation_checkpoint")
