"""Сохранённые прогоны, снимки и результаты предложений ВКР."""

from datetime import datetime
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import CheckConstraint, ForeignKey, Index, LargeBinary, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, CreatedAtMixin, UUIDPrimaryKeyMixin, literal_values
from app.core.events import VkrProposalStatus


class Proposal(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "vkr_proposals"
    __table_args__ = (
        CheckConstraint(f"status IN ({literal_values(VkrProposalStatus)})", name="status"),
        Index("ix_vkr_proposals_project_created", "project_id", "created_at", "id"),
        Index("ix_vkr_proposals_status_queued", "status", "last_enqueued_at"),
    )

    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    base_revision: Mapped[int]
    section_id: Mapped[str | None] = mapped_column(String(128))
    status: Mapped[VkrProposalStatus] = mapped_column(String(16))
    last_enqueued_at: Mapped[datetime] = mapped_column(server_default=func.now())
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    request_text: Mapped[str | None] = mapped_column(Text, deferred=True)
    # Метаданные снимка. Содержимое хранится по файлам в ProposalSnapshotFile.
    snapshot: Mapped[dict[str, JsonValue] | None] = mapped_column(
        JSONB(none_as_null=True), deferred=True
    )
    summary: Mapped[str] = mapped_column(Text, default="", server_default="")
    error: Mapped[str | None] = mapped_column(Text)
    build: Mapped[dict[str, JsonValue] | None] = mapped_column(JSONB(none_as_null=True))
    hunks: Mapped[list[dict[str, JsonValue]]] = mapped_column(JSONB, default=list, deferred=True)
    # Приватный PDF ограничен штатным MAX_PDF_BYTES и удаляется каскадом вместе с проектом.
    preview: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)


class ProposalSnapshotFile(Base):
    """Один файл базового снимка, включая извлечённый контекст материала."""

    __tablename__ = "vkr_proposal_snapshot_files"

    proposal_id: Mapped[UUID] = mapped_column(
        ForeignKey("vkr_proposals.id", ondelete="CASCADE"), primary_key=True
    )
    path: Mapped[str] = mapped_column(String(255), primary_key=True)
    data: Mapped[dict[str, JsonValue]] = mapped_column(JSONB)


class ProposalBlob(Base):
    """Бинарные входы снимка, пока черновик может их прочитать."""

    __tablename__ = "vkr_proposal_blobs"

    proposal_id: Mapped[UUID] = mapped_column(
        ForeignKey("vkr_proposals.id", ondelete="CASCADE"), primary_key=True
    )
    sha256: Mapped[str] = mapped_column(String(64), primary_key=True, index=True)
