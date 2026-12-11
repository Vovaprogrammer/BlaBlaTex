"""Состояние фонового импорта, предпросмотр и принадлежащие импорту blob'ы."""

from datetime import datetime
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, CreatedAtMixin, UUIDPrimaryKeyMixin, literal_values
from app.modules.vkr_imports.schemas import ImportStatus


class VkrImport(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "vkr_imports"
    __table_args__ = (
        UniqueConstraint("project_id", "request_id"),
        CheckConstraint(f"status IN ({literal_values(ImportStatus)})", name="status"),
        Index("ix_vkr_imports_status_available_at", "status", "available_at"),
        Index("ix_vkr_imports_expires_at", "expires_at"),
    )

    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    request_id: Mapped[UUID]
    request_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[ImportStatus] = mapped_column(String(16))
    expires_at: Mapped[datetime | None]
    available_at: Mapped[datetime | None]
    lease_id: Mapped[UUID | None]
    attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    input_sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    document: Mapped[dict[str, JsonValue] | None] = mapped_column(
        JSONB(none_as_null=True), deferred=True
    )
    report: Mapped[dict[str, JsonValue] | None] = mapped_column(JSONB(none_as_null=True))
    error: Mapped[str | None] = mapped_column(String(256))
    preview_id: Mapped[UUID | None]
    preview: Mapped[dict[str, JsonValue] | None] = mapped_column(
        JSONB(none_as_null=True), deferred=True
    )
    changeset_id: Mapped[UUID | None]


class VkrImportImage(Base):
    __tablename__ = "vkr_import_images"

    import_id: Mapped[UUID] = mapped_column(
        ForeignKey("vkr_imports.id", ondelete="CASCADE"), primary_key=True
    )
    name: Mapped[str] = mapped_column(String(32), primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    mime: Mapped[str] = mapped_column(String(16))
    size: Mapped[int] = mapped_column(BigInteger)
