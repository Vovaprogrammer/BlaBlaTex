"""Подписанные сканы ВКР.

Revision ID: 9a05f85443ce
Revises: 3f083dc16af2
Create Date: 2026-12-05 17:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "9a05f85443ce"
down_revision: str | Sequence[str] | None = "3f083dc16af2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "vkr_scans",
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("slot", sa.String(length=20), nullable=False),
        sa.Column("filename", sa.String(length=100), nullable=False),
        sa.Column("mime", sa.String(length=32), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("blob_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "slot IN ('title', 'assignment', 'supervisor_review', 'review')",
            name=op.f("ck_vkr_scans_slot"),
        ),
        sa.CheckConstraint(
            "mime IN ('application/pdf', 'image/png', 'image/jpeg')", name=op.f("ck_vkr_scans_mime")
        ),
        sa.CheckConstraint("size > 0", name=op.f("ck_vkr_scans_size_positive")),
        sa.ForeignKeyConstraint(
            ("project_id",),
            ("projects.id",),
            name=op.f("fk_vkr_scans_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("project_id", "slot", name=op.f("pk_vkr_scans")),
    )
    op.create_index(op.f("ix_vkr_scans_blob_sha256"), "vkr_scans", ["blob_sha256"])


def downgrade() -> None:
    op.drop_index(op.f("ix_vkr_scans_blob_sha256"), table_name="vkr_scans")
    op.drop_table("vkr_scans")
