"""Хранение профилей и кодов руководителей ВКР."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, CreatedAtMixin, UUIDPrimaryKeyMixin
from app.modules.vkr_supervision.schemas import PROFILE_TEXT_MAX_LENGTH


class Supervisor(Base):
    __tablename__ = "vkr_supervisors"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    full_name: Mapped[str] = mapped_column(String(PROFILE_TEXT_MAX_LENGTH))
    position: Mapped[str] = mapped_column(String(PROFILE_TEXT_MAX_LENGTH))
    degree: Mapped[str | None] = mapped_column(String(PROFILE_TEXT_MAX_LENGTH))
    department: Mapped[str] = mapped_column(String(PROFILE_TEXT_MAX_LENGTH))
    code_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    encrypted_code: Mapped[str | None] = mapped_column(String(255))


class Link(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "vkr_supervision_links"
    __table_args__ = (
        Index(
            "ix_vkr_supervision_links_supervisor_created_id", "supervisor_id", "created_at", "id"
        ),
    )

    project_id: Mapped[UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), unique=True
    )
    supervisor_id: Mapped[UUID] = mapped_column(
        ForeignKey("vkr_supervisors.user_id", ondelete="CASCADE")
    )


class Preview(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "vkr_supervision_previews"
    __table_args__ = (
        Index("ix_vkr_supervision_previews_project_supervisor", "project_id", "supervisor_id"),
    )

    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    supervisor_id: Mapped[UUID] = mapped_column(
        ForeignKey("vkr_supervisors.user_id", ondelete="CASCADE"), index=True
    )
    code_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime]
    # Храним принятое решение после отвязки, чтобы старый запрос не привязал работу заново.
    confirmed_link_id: Mapped[UUID | None]
