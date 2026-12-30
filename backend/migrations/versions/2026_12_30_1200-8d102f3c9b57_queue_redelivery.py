"""Время последней попытки повторной доставки сборки или прогона."""

import sqlalchemy as sa
from alembic import op

revision = "8d102f3c9b57"
down_revision = "efa7d8ec19ac"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("builds", "agent_runs"):
        op.add_column(table, sa.Column("last_retry_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    for table in ("agent_runs", "builds"):
        op.drop_column(table, "last_retry_at")
