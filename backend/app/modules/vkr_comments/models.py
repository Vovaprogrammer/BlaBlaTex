"""Замечания принадлежат отправке и переживают удаление связи."""

from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import CheckConstraint, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, CreatedAtMixin, UUIDPrimaryKeyMixin
from app.modules.vkr_comments.schemas import CommentStatus


class Comment(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "vkr_comments"
    __table_args__ = (CheckConstraint("status IN ('open', 'fixed', 'closed')", name="status"),)

    project_id: Mapped[UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    submission_id: Mapped[UUID] = mapped_column(
        ForeignKey("vkr_submissions.id", ondelete="CASCADE")
    )
    author_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    text: Mapped[str] = mapped_column(Text)
    anchor: Mapped[dict[str, JsonValue]] = mapped_column(JSONB)
    suggestion: Mapped[str | None] = mapped_column(Text)
    changeset_id: Mapped[UUID | None]
    status: Mapped[CommentStatus] = mapped_column(String(12), default="open", server_default="open")


class Reply(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "vkr_comment_replies"

    comment_id: Mapped[UUID] = mapped_column(
        ForeignKey("vkr_comments.id", ondelete="CASCADE"), index=True
    )
    author_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    by_supervisor: Mapped[bool]
    text: Mapped[str] = mapped_column(Text)
