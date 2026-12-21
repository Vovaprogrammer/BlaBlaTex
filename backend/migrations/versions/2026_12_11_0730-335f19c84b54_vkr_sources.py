"""Библиотека источников проекта ВКР.

Revision ID: 335f19c84b54
Revises: 7ba9887e2a41
Create Date: 2026-12-11 07:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "335f19c84b54"
down_revision: str | Sequence[str] | None = "7ba9887e2a41"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "vkr_sources",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("method", sa.String(12), nullable=False),
        sa.Column("external_id", sa.String(250), nullable=True),
        sa.Column("record", postgresql.JSONB(), nullable=False),
        sa.Column("needs_review", sa.Boolean(), nullable=False),
        sa.Column("pdf_file_id", sa.Uuid(), nullable=True),
        sa.Column("pdf_version", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "method IN ('manual', 'crossref', 'openalex', 'website', 'pdf')",
            name=op.f("ck_vkr_sources_method"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_vkr_sources_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["pdf_file_id"],
            ["files.id"],
            name=op.f("fk_vkr_sources_pdf_file_id_files"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vkr_sources")),
    )
    op.create_index("ix_vkr_sources_project_position", "vkr_sources", ["project_id", "position"])
    op.create_index(op.f("ix_vkr_sources_pdf_file_id"), "vkr_sources", ["pdf_file_id"])


def downgrade() -> None:
    op.drop_table("vkr_sources")
