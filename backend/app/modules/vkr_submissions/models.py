"""Замороженные версии, файлы и артефакты ВКР."""

from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import CheckConstraint, ForeignKey, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, CreatedAtMixin, UUIDPrimaryKeyMixin
from app.modules.projects.paths import MAX_PATH_LENGTH
from app.modules.vkr_submissions.schemas import SubmittedDocument


class Submission(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "vkr_submissions"
    __table_args__ = (
        UniqueConstraint("project_id", "number"),
        UniqueConstraint("project_id", "request_id"),
    )

    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    number: Mapped[int]
    request_id: Mapped[UUID]
    request: Mapped[dict[str, JsonValue]] = mapped_column(JSONB)
    # Метаданные компиляции и замороженной карты нужны в том числе сравнению версий B5.9.
    snapshot: Mapped[dict[str, JsonValue]] = mapped_column(JSONB)
    outline: Mapped[dict[str, JsonValue]] = mapped_column(JSONB)
    report: Mapped[dict[str, JsonValue]] = mapped_column(JSONB)


class SubmissionFile(Base):
    __tablename__ = "vkr_submission_files"

    submission_id: Mapped[UUID] = mapped_column(
        ForeignKey("vkr_submissions.id", ondelete="CASCADE"), primary_key=True
    )
    path: Mapped[str] = mapped_column(String(MAX_PATH_LENGTH, collation="C"), primary_key=True)
    data: Mapped[dict[str, JsonValue]] = mapped_column(JSONB)
    blob_sha256: Mapped[str | None] = mapped_column(String(64), index=True)


class SubmissionPdf(Base):
    __tablename__ = "vkr_submission_pdfs"
    __table_args__ = (CheckConstraint("document IN ('main', 'slides')", name="document"),)

    submission_id: Mapped[UUID] = mapped_column(
        ForeignKey("vkr_submissions.id", ondelete="CASCADE"), primary_key=True
    )
    document: Mapped[SubmittedDocument] = mapped_column(String(16), primary_key=True)
    # Источник PDF для отчёта. Ссылка на сам PDF принадлежит отправке.
    build_id: Mapped[UUID]
    filename: Mapped[str] = mapped_column(String(260))
    pages: Mapped[int | None]
    pdf_sha256: Mapped[str] = mapped_column(String(64), index=True)
    synctex_sha256: Mapped[str | None] = mapped_column(String(64), index=True)
