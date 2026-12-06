"""Редакция исходников карты в сборке ВКР.

Revision ID: 7ba9887e2a41
Revises: e93ee82da271
Create Date: 2026-12-06 10:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "7ba9887e2a41"
down_revision: str | Sequence[str] | None = "e93ee82da271"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("builds", sa.Column("vkr_source_revision", sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column("builds", "vkr_source_revision")
