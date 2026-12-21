"""Состояние импорта Word и ссылки на временные изображения.

Revision ID: 471bb8a551ab
Revises: 4db4f30368a1
Create Date: 2026-12-11 13:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "471bb8a551ab"
down_revision: str | Sequence[str] | None = "4db4f30368a1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "vkr_imports",
        sa.Column("id", sa.Uuid(), server_default=sa.func.gen_random_uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("available_at", sa.DateTime(timezone=True)),
        sa.Column("lease_id", sa.Uuid()),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("input_sha256", sa.String(64)),
        sa.Column("document", JSONB()),
        sa.Column("report", JSONB()),
        sa.Column("error", sa.String(256)),
        sa.Column("preview_id", sa.Uuid()),
        sa.Column("preview", JSONB()),
        sa.Column("changeset_id", sa.Uuid()),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'ready', 'failed', 'applied')", name="status"
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "request_id"),
    )
    op.create_index("ix_vkr_imports_status_available_at", "vkr_imports", ["status", "available_at"])
    op.create_index("ix_vkr_imports_expires_at", "vkr_imports", ["expires_at"])
    op.create_index("ix_vkr_imports_input_sha256", "vkr_imports", ["input_sha256"])
    op.create_table(
        "vkr_import_images",
        sa.Column("import_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(32), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("mime", sa.String(16), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(["import_id"], ["vkr_imports.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("import_id", "name"),
    )
    op.create_index("ix_vkr_import_images_sha256", "vkr_import_images", ["sha256"])


def downgrade() -> None:
    op.drop_table("vkr_import_images")
    op.drop_table("vkr_imports")
