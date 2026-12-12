"""Сохраняет занятость очереди, пока воркер завершает отозванный прогон."""

import sqlalchemy as sa
from alembic import op

revision = "efa7d8ec19ac"
down_revision = "b6ab769a5462"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "vkr_ai_active_runs",
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_vkr_ai_active_runs_expires_at", "vkr_ai_active_runs", ["expires_at"])


def downgrade() -> None:
    op.drop_table("vkr_ai_active_runs")
