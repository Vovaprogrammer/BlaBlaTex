"""Одно активное задание или готовый результат для каждого входа."""

import sqlalchemy as sa
from alembic import op

revision = "b6ab769a5462"
down_revision = "cf7e679bc531"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "uq_vkr_ai_jobs_input",
        "vkr_ai_jobs",
        ["user_id", "project_id", "kind", "revision"],
        unique=True,
        postgresql_where=sa.text("status <> 'failed'"),
    )


def downgrade() -> None:
    op.drop_index("uq_vkr_ai_jobs_input", table_name="vkr_ai_jobs")
