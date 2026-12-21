"""Непрочитанные события проверки ВКР."""

import sqlalchemy as sa
from alembic import op

revision = "2ca457a868a2"
down_revision = "b942a1928e77"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "vkr_activity",
        sa.Column("position", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "cursor",
            sa.Uuid(),
            server_default=sa.func.gen_random_uuid(),
            nullable=False,
            unique=True,
        ),
        sa.Column(
            "project_id",
            sa.Uuid(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("recipient_id", sa.Uuid(), nullable=False),
        sa.Column(
            "link_id", sa.Uuid(), sa.ForeignKey("vkr_supervision_links.id", ondelete="CASCADE")
        ),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.CheckConstraint(
            "kind IN ('submissions', 'comments', 'statuses')", name=op.f("ck_vkr_activity_kind")
        ),
    )
    op.create_index("ix_vkr_activity_project_id", "vkr_activity", ["project_id"])
    op.create_index("ix_vkr_activity_link_id", "vkr_activity", ["link_id"])
    op.create_index(
        "ix_vkr_activity_recipient_project",
        "vkr_activity",
        ["recipient_id", "project_id", "position"],
    )


def downgrade() -> None:
    op.drop_table("vkr_activity")
