"""Очередь аналитических действий ВКР."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import CheckConstraint, ForeignKey, Index, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, CreatedAtMixin, UUIDPrimaryKeyMixin, literal_values
from app.core.events import VkrProposalStatus

Kind = Literal["changes_summary", "chapter_summary", "content_review"]


class Job(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "vkr_ai_jobs"
    __table_args__ = (
        CheckConstraint(f"status IN ({literal_values(VkrProposalStatus)})", name="status"),
        CheckConstraint(f"kind IN ({literal_values(Kind)})", name="kind"),
        Index("ix_vkr_ai_jobs_queue", "user_id", "status", "created_at"),
        Index("ix_vkr_ai_jobs_delivery", "status", "last_enqueued_at"),
        Index(
            "uq_vkr_ai_jobs_input",
            "user_id",
            "project_id",
            "kind",
            "revision",
            unique=True,
            postgresql_where=text("status <> 'failed'"),
        ),
    )

    project_id: Mapped[UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    link_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("vkr_supervision_links.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[Kind] = mapped_column(String(24))
    revision: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, JsonValue] | None] = mapped_column(
        JSONB(none_as_null=True), deferred=True
    )
    status: Mapped[VkrProposalStatus] = mapped_column(String(16), default="queued")
    last_enqueued_at: Mapped[datetime] = mapped_column(server_default=func.now())
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    result: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)


class ActiveRun(Base):
    """Занимает очередь до остановки воркера, в том числе после удаления задания."""

    __tablename__ = "vkr_ai_active_runs"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    job_id: Mapped[UUID]
    expires_at: Mapped[datetime] = mapped_column(index=True)
