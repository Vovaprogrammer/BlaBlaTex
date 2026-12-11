"""Разбивает снимки предложений ВКР по файлам.

Revision ID: 3c971bda6ec8
Revises: ca430f5e942d
Create Date: 2026-12-11 10:40:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "3c971bda6ec8"
down_revision: str | Sequence[str] | None = "ca430f5e942d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "vkr_proposal_snapshot_files",
        sa.Column("proposal_id", sa.Uuid(), nullable=False),
        sa.Column("path", sa.String(255), nullable=False),
        sa.Column("data", JSONB(), nullable=False),
        sa.ForeignKeyConstraint(["proposal_id"], ["vkr_proposals.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("proposal_id", "path"),
    )
    op.execute(
        """
        INSERT INTO vkr_proposal_snapshot_files (proposal_id, path, data)
        SELECT p.id, file.key, file.value
          FROM vkr_proposals AS p
          CROSS JOIN LATERAL jsonb_each(p.snapshot->'files') AS file
        """
    )
    op.execute(
        """
        UPDATE vkr_proposals AS p
           SET snapshot = (p.snapshot - 'files') || jsonb_build_object(
               'total_bytes',
               COALESCE((
                   SELECT SUM((f.data->'info'->>'size')::bigint)
                     FROM vkr_proposal_snapshot_files AS f
                    WHERE f.proposal_id = p.id
               ), 0) + COALESCE((
                   SELECT SUM(s.size) FROM vkr_scans AS s WHERE s.project_id = p.project_id
               ), 0)
           )
         WHERE p.snapshot IS NOT NULL
        """
    )


def downgrade() -> None:
    op.execute(
        """
        UPDATE vkr_proposals AS p
           SET snapshot = (p.snapshot - 'total_bytes') || jsonb_build_object(
               'files',
               COALESCE((
                   SELECT jsonb_object_agg(f.path, f.data)
                     FROM vkr_proposal_snapshot_files AS f
                    WHERE f.proposal_id = p.id
               ), '{}'::jsonb)
           )
         WHERE p.snapshot IS NOT NULL
        """
    )
    op.drop_table("vkr_proposal_snapshot_files")
