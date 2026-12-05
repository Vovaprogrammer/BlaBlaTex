"""Виды документов сборки.

Revision ID: e93ee82da271
Revises: 9a05f85443ce
Create Date: 2026-12-05 18:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e93ee82da271"
down_revision: str | Sequence[str] | None = "9a05f85443ce"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "builds", sa.Column("document", sa.String(16), server_default="main", nullable=False)
    )
    op.create_check_constraint(
        op.f("ck_builds_document"),
        "builds",
        "document IN ('main', 'electronic', 'slides', 'handout')",
    )
    op.drop_index("ix_builds_one_queued_per_project", table_name="builds")
    op.create_index(
        "ix_builds_one_queued_per_document",
        "builds",
        ["project_id", "document"],
        unique=True,
        postgresql_where=sa.text("status = 'queued'"),
    )
    op.drop_index("ix_builds_project_id_created_at", table_name="builds")
    op.create_index(
        "ix_builds_project_document_created_at", "builds", ["project_id", "document", "created_at"]
    )


def downgrade() -> None:
    # Старые версии считают все сборки сборками записки. Сохраняем только её историю.
    op.execute("DELETE FROM builds WHERE document <> 'main'")
    op.drop_index("ix_builds_project_document_created_at", table_name="builds")
    op.create_index("ix_builds_project_id_created_at", "builds", ["project_id", "created_at"])
    op.drop_index("ix_builds_one_queued_per_document", table_name="builds")
    op.create_index(
        "ix_builds_one_queued_per_project",
        "builds",
        ["project_id"],
        unique=True,
        postgresql_where=sa.text("status = 'queued'"),
    )
    op.drop_constraint(op.f("ck_builds_document"), "builds", type_="check")
    op.drop_column("builds", "document")
