"""Ответы и состояние замечаний руководителя."""

import sqlalchemy as sa
from alembic import op

revision = "b942a1928e77"
down_revision = "7e369fbc271a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("vkr_comments", sa.Column("suggestion", sa.Text()))
    op.add_column("vkr_comments", sa.Column("changeset_id", sa.Uuid()))
    op.add_column(
        "vkr_comments", sa.Column("status", sa.String(12), nullable=False, server_default="open")
    )
    op.create_check_constraint(
        op.f("ck_vkr_comments_status"), "vkr_comments", "status IN ('open', 'fixed', 'closed')"
    )
    op.create_table(
        "vkr_comment_replies",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.func.gen_random_uuid()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "comment_id",
            sa.Uuid(),
            sa.ForeignKey("vkr_comments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("author_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("by_supervisor", sa.Boolean(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
    )
    op.create_index("ix_vkr_comment_replies_comment_id", "vkr_comment_replies", ["comment_id"])


def downgrade() -> None:
    op.drop_table("vkr_comment_replies")
    op.drop_constraint(op.f("ck_vkr_comments_status"), "vkr_comments", type_="check")
    op.drop_column("vkr_comments", "status")
    op.drop_column("vkr_comments", "changeset_id")
    op.drop_column("vkr_comments", "suggestion")
