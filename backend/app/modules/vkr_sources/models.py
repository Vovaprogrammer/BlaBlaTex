"""Библиотека источников проекта ВКР."""

import uuid

from pydantic import JsonValue
from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Identity, Index, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, UUIDPrimaryKeyMixin, literal_values
from app.modules.vkr_sources.schemas import SourceMethod


class VkrSource(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "vkr_sources"
    __table_args__ = (
        CheckConstraint(f"method IN ({literal_values(SourceMethod)})", name="method"),
        Index("ix_vkr_sources_project_position", "project_id", "position"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(BigInteger, Identity())
    method: Mapped[SourceMethod] = mapped_column(String(12))
    external_id: Mapped[str | None] = mapped_column(String(250))
    record: Mapped[dict[str, JsonValue]] = mapped_column(JSONB)
    needs_review: Mapped[bool]
    pdf_file_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("files.id", ondelete="SET NULL"), index=True
    )
    pdf_version: Mapped[int | None]

    @property
    def cite_key(self) -> str:
        return f"bbtsrc-{self.id.hex}"
