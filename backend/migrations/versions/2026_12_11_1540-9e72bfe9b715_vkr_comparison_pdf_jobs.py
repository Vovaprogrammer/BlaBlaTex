"""Попытки сборки PDF сравнения ВКР.

Revision ID: 9e72bfe9b715
Revises: d67f5d2528b9
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "9e72bfe9b715"
down_revision: str | Sequence[str] | None = "d67f5d2528b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "vkr_comparison_pdf_jobs",
        sa.Column("comparison_id", sa.Uuid(), nullable=False),
        sa.Column("render_version", sa.Integer(), nullable=False),
        sa.Column("attempt_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.String(32), nullable=True),
        sa.Column("compiler_version", sa.String(128), nullable=True),
        sa.Column("pdf_sha256", sa.String(64), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["comparison_id"], ["vkr_comparisons.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("comparison_id", "render_version"),
        sa.UniqueConstraint("attempt_id"),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'ready', 'error', 'timeout')",
            name=op.f("ck_vkr_comparison_pdf_jobs_status"),
        ),
        sa.CheckConstraint(
            "(status = 'ready') = (pdf_sha256 IS NOT NULL)",
            name=op.f("ck_vkr_comparison_pdf_jobs_artifact"),
        ),
    )
    op.create_index(
        op.f("ix_vkr_comparison_pdf_jobs_pdf_sha256"), "vkr_comparison_pdf_jobs", ["pdf_sha256"]
    )


def downgrade() -> None:
    op.drop_table("vkr_comparison_pdf_jobs")
