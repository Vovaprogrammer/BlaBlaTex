"""Связывает руководителей с работами после явного подтверждения.

Revision ID: 4db4f30368a1
Revises: f89a287b412c
Create Date: 2026-12-11 13:15:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "4db4f30368a1"
down_revision: str | Sequence[str] | None = "f89a287b412c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "vkr_supervision_links",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("supervisor_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["supervisor_id"], ["vkr_supervisors.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id"),
    )
    op.create_index(
        "ix_vkr_supervision_links_supervisor_created_id",
        "vkr_supervision_links",
        ["supervisor_id", "created_at", "id"],
    )
    op.create_table(
        "vkr_supervision_previews",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("supervisor_id", sa.Uuid(), nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confirmed_link_id", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["supervisor_id"], ["vkr_supervisors.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_vkr_supervision_previews_supervisor_id", "vkr_supervision_previews", ["supervisor_id"]
    )
    op.create_index(
        "ix_vkr_supervision_previews_project_supervisor",
        "vkr_supervision_previews",
        ["project_id", "supervisor_id"],
    )


def downgrade() -> None:
    op.drop_table("vkr_supervision_previews")
    op.drop_table("vkr_supervision_links")
