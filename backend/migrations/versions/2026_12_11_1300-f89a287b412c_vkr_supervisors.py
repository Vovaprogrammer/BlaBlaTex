"""Хранит профили и коды руководителей ВКР.

Revision ID: f89a287b412c
Revises: 3c971bda6ec8
Create Date: 2026-12-11 13:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f89a287b412c"
down_revision: str | Sequence[str] | None = "3c971bda6ec8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "vkr_supervisors",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("full_name", sa.String(200), nullable=False),
        sa.Column("position", sa.String(200), nullable=False),
        sa.Column("degree", sa.String(200), nullable=True),
        sa.Column("department", sa.String(200), nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=True),
        sa.Column("encrypted_code", sa.String(255), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id"),
        sa.UniqueConstraint("code_hash"),
    )


def downgrade() -> None:
    op.drop_table("vkr_supervisors")
