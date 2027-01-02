"""Store one private recovery point on a running evaluation Task."""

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
