"""Record which attempt can be canceled while running, and its model usage."""

import sqlalchemy as sa
from alembic import op

revision = "015"
down_revision = "014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agentlens_task", sa.Column("judge_usage", sa.JSON(), nullable=True))
    op.add_column("agentlens_task", sa.Column("cancelable_attempt", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("agentlens_task", "cancelable_attempt")
    op.drop_column("agentlens_task", "judge_usage")
