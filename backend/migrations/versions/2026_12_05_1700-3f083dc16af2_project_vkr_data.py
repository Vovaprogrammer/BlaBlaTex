"""Данные титула и задания ВКР.

Revision ID: 3f083dc16af2
Revises: eca77ee32f1b
Create Date: 2026-12-05 17:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "3f083dc16af2"
down_revision: str | Sequence[str] | None = "eca77ee32f1b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("vkr_data", postgresql.JSONB(), nullable=True))
    op.create_check_constraint(
        op.f("ck_projects_vkr_data_kind"), "projects", "kind = 'vkr' OR vkr_data IS NULL"
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_projects_vkr_data_kind"), "projects", type_="check")
    op.drop_column("projects", "vkr_data")
