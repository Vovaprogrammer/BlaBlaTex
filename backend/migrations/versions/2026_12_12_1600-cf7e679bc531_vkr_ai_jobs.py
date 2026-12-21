"""Задания ИИ принадлежат инициатору и действующей связи с руководителем."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "cf7e679bc531"
down_revision = "2ca457a868a2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "vkr_ai_jobs",
        sa.Column("id", sa.Uuid(), server_default=sa.func.gen_random_uuid(), primary_key=True),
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
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "link_id", sa.Uuid(), sa.ForeignKey("vkr_supervision_links.id", ondelete="CASCADE")
        ),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("revision", sa.String(64), nullable=False),
        sa.Column("payload", JSONB()),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column(
            "last_enqueued_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("result", sa.Text()),
        sa.Column("error", sa.Text()),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'done', 'failed')", name=op.f("ck_vkr_ai_jobs_status")
        ),
        sa.CheckConstraint(
            "kind IN ('changes_summary', 'chapter_summary', 'content_review')",
            name=op.f("ck_vkr_ai_jobs_kind"),
        ),
    )
    op.create_index("ix_vkr_ai_jobs_project_id", "vkr_ai_jobs", ["project_id"])
    op.create_index("ix_vkr_ai_jobs_link_id", "vkr_ai_jobs", ["link_id"])
    op.create_index("ix_vkr_ai_jobs_queue", "vkr_ai_jobs", ["user_id", "status", "created_at"])
    op.create_index("ix_vkr_ai_jobs_delivery", "vkr_ai_jobs", ["status", "last_enqueued_at"])


def downgrade() -> None:
    op.drop_table("vkr_ai_jobs")
