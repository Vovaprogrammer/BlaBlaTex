"""Отправки ВКР и отпечатки входов сборок.

Revision ID: 6b9db2c514a0
Revises: 471bb8a551ab
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "6b9db2c514a0"
down_revision: str | Sequence[str] | None = "471bb8a551ab"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("builds", sa.Column("vkr_inputs_digest", sa.String(64)))
    op.create_table(
        "vkr_submissions",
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
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("request", JSONB(), nullable=False),
        sa.Column("snapshot", JSONB(), nullable=False),
        sa.Column("outline", JSONB(), nullable=False),
        sa.Column("report", JSONB(), nullable=False),
        sa.UniqueConstraint("project_id", "number"),
        sa.UniqueConstraint("project_id", "request_id"),
    )
    op.create_table(
        "vkr_submission_files",
        sa.Column(
            "submission_id",
            sa.Uuid(),
            sa.ForeignKey("vkr_submissions.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("path", sa.String(255, collation="C"), primary_key=True),
        sa.Column("data", JSONB(), nullable=False),
        sa.Column("blob_sha256", sa.String(64)),
    )
    op.create_index("ix_vkr_submission_files_blob_sha256", "vkr_submission_files", ["blob_sha256"])
    op.create_table(
        "vkr_submission_pdfs",
        sa.Column(
            "submission_id",
            sa.Uuid(),
            sa.ForeignKey("vkr_submissions.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("document", sa.String(16), primary_key=True),
        sa.Column("build_id", sa.Uuid(), nullable=False),
        sa.Column("filename", sa.String(260), nullable=False),
        sa.Column("pages", sa.Integer()),
        sa.Column("pdf_sha256", sa.String(64), nullable=False),
        sa.Column("synctex_sha256", sa.String(64)),
        sa.CheckConstraint("document IN ('main', 'slides')", name="document"),
    )
    op.create_index("ix_vkr_submission_pdfs_pdf_sha256", "vkr_submission_pdfs", ["pdf_sha256"])
    op.create_index(
        "ix_vkr_submission_pdfs_synctex_sha256", "vkr_submission_pdfs", ["synctex_sha256"]
    )


def downgrade() -> None:
    op.drop_table("vkr_submission_pdfs")
    op.drop_table("vkr_submission_files")
    op.drop_table("vkr_submissions")
    op.drop_column("builds", "vkr_inputs_digest")
