"""Сравнения отправок ВКР.

Revision ID: d67f5d2528b9
Revises: de0ab538fd6d
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d67f5d2528b9"
down_revision: str | Sequence[str] | None = "de0ab538fd6d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "vkr_comparisons",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("from_submission_id", sa.Uuid(), nullable=False),
        sa.Column("to_submission_id", sa.Uuid(), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["from_submission_id"], ["vkr_submissions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["to_submission_id"], ["vkr_submissions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "from_submission_id", "to_submission_id"),
    )
    op.create_index(
        op.f("ix_vkr_comparisons_from_submission_id"), "vkr_comparisons", ["from_submission_id"]
    )
    op.create_index(
        op.f("ix_vkr_comparisons_to_submission_id"), "vkr_comparisons", ["to_submission_id"]
    )


def downgrade() -> None:
    op.drop_table("vkr_comparisons")
