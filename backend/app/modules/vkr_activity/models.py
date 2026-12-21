"""События проверки, ожидающие просмотра получателем."""

from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Identity, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class Activity(Base):
    __tablename__ = "vkr_activity"
    __table_args__ = (
        CheckConstraint("kind IN ('submissions', 'comments', 'statuses')", name="kind"),
        Index("ix_vkr_activity_recipient_project", "recipient_id", "project_id", "position"),
    )

    position: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    cursor: Mapped[UUID] = mapped_column(server_default=func.gen_random_uuid(), unique=True)
    project_id: Mapped[UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    recipient_id: Mapped[UUID]
    link_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("vkr_supervision_links.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(12))
