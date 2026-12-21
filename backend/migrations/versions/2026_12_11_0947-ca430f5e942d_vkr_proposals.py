"""Черновые предложения ВКР.

Revision ID: ca430f5e942d
Revises: 335f19c84b54
Create Date: 2026-12-11 09:47:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "ca430f5e942d"
down_revision: str | Sequence[str] | None = "335f19c84b54"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "vkr_proposals",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("base_revision", sa.Integer(), nullable=False),
        sa.Column("section_id", sa.String(128)),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column(
            "last_enqueued_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("request_text", sa.Text()),
        sa.Column("snapshot", JSONB()),
        sa.Column("summary", sa.Text(), server_default="", nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("build", JSONB()),
        sa.Column("hunks", JSONB(), nullable=False),
        sa.Column("preview", sa.LargeBinary()),
        sa.CheckConstraint("status IN ('queued', 'running', 'done', 'failed')", name="status"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_vkr_proposals_project_created", "vkr_proposals", ["project_id", "created_at", "id"]
    )
    op.create_index(
        "ix_vkr_proposals_status_queued", "vkr_proposals", ["status", "last_enqueued_at"]
    )

    op.create_table(
        "vkr_proposal_blobs",
        sa.Column("proposal_id", sa.Uuid(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.ForeignKeyConstraint(["proposal_id"], ["vkr_proposals.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("proposal_id", "sha256"),
    )
    op.create_index("ix_vkr_proposal_blobs_sha256", "vkr_proposal_blobs", ["sha256"])


def downgrade() -> None:
    op.drop_table("vkr_proposal_blobs")
    op.drop_table("vkr_proposals")
