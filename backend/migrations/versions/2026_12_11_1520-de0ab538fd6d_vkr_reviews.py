"""Решения по отправкам и проверенные редакции глав.

Revision ID: de0ab538fd6d
Revises: 6b9db2c514a0
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "de0ab538fd6d"
down_revision: str | Sequence[str] | None = "6b9db2c514a0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("vkr_submissions", sa.Column("chapter_revisions", JSONB()))
    op.create_table(
        "vkr_submission_reviews",
        sa.Column(
            "submission_id",
            sa.Uuid(),
            sa.ForeignKey("vkr_submissions.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("link_id", sa.Uuid(), nullable=False),
        sa.Column("decision", sa.String(16), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("decision IN ('needs_revision', 'accepted')", name="decision"),
    )
    op.create_table(
        "vkr_chapter_reviews",
        sa.Column(
            "submission_id",
            sa.Uuid(),
            sa.ForeignKey("vkr_submissions.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("section_id", sa.String(255), primary_key=True),
        sa.Column("link_id", sa.Uuid(), nullable=False),
        sa.Column("identity", sa.String(64)),
        sa.Column("digest", sa.String(64), nullable=False),
    )
    op.create_index("ix_vkr_chapter_reviews_identity", "vkr_chapter_reviews", ["identity"])
    op.create_table(
        "vkr_work_reviews",
        sa.Column(
            "project_id",
            sa.Uuid(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "latest_submitted_id",
            sa.Uuid(),
            sa.ForeignKey("vkr_submissions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "latest_reviewed_id",
            sa.Uuid(),
            sa.ForeignKey("vkr_submissions.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "accepted_submission_id",
            sa.Uuid(),
            sa.ForeignKey("vkr_submissions.id", ondelete="SET NULL"),
        ),
    )
    op.execute(
        """
        INSERT INTO vkr_work_reviews (project_id, latest_submitted_id)
        SELECT DISTINCT ON (project_id) project_id, id
        FROM vkr_submissions
        ORDER BY project_id, number DESC
        """
    )


def downgrade() -> None:
    op.drop_table("vkr_work_reviews")
    op.drop_table("vkr_chapter_reviews")
    op.drop_table("vkr_submission_reviews")
    op.drop_column("vkr_submissions", "chapter_revisions")
