"""Замечания к отправленным версиям ВКР."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "7e369fbc271a"
down_revision = "9e72bfe9b715"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "vkr_comments",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.func.gen_random_uuid()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "project_id",
            sa.Uuid(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "submission_id",
            sa.Uuid(),
            sa.ForeignKey("vkr_submissions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("author_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("anchor", JSONB(), nullable=False),
    )
    op.create_index("ix_vkr_comments_project_id", "vkr_comments", ["project_id"])


def downgrade() -> None:
    op.drop_table("vkr_comments")
