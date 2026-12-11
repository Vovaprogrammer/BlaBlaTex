"""Замороженные версии, файлы и артефакты ВКР."""

from datetime import datetime
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import CheckConstraint, ForeignKey, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, CreatedAtMixin, UpdatedAtMixin, UUIDPrimaryKeyMixin
from app.modules.projects.paths import MAX_PATH_LENGTH
from app.modules.vkr_submissions.comparison_schemas import PdfStatus
from app.modules.vkr_submissions.schemas import ReviewDecision, SubmittedDocument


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
    chapter_revisions: Mapped[dict[str, JsonValue] | None] = mapped_column(JSONB(none_as_null=True))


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


class SubmissionReview(CreatedAtMixin, Base):
    __tablename__ = "vkr_submission_reviews"
    __table_args__ = (
        CheckConstraint("decision IN ('needs_revision', 'accepted')", name="decision"),
    )

    submission_id: Mapped[UUID] = mapped_column(
        ForeignKey("vkr_submissions.id", ondelete="CASCADE"), primary_key=True
    )
    link_id: Mapped[UUID]
    decision: Mapped[ReviewDecision] = mapped_column(String(16))


class ChapterReview(Base):
    __tablename__ = "vkr_chapter_reviews"

    submission_id: Mapped[UUID] = mapped_column(
        ForeignKey("vkr_submissions.id", ondelete="CASCADE"), primary_key=True
    )
    section_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    link_id: Mapped[UUID]
    identity: Mapped[str | None] = mapped_column(String(64), index=True)
    digest: Mapped[str] = mapped_column(String(64))


class WorkReview(Base):
    __tablename__ = "vkr_work_reviews"

    project_id: Mapped[UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    latest_submitted_id: Mapped[UUID] = mapped_column(
        ForeignKey("vkr_submissions.id", ondelete="CASCADE")
    )
    latest_reviewed_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("vkr_submissions.id", ondelete="SET NULL")
    )
    accepted_submission_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("vkr_submissions.id", ondelete="SET NULL")
    )


class Comparison(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "vkr_comparisons"
    __table_args__ = (UniqueConstraint("project_id", "from_submission_id", "to_submission_id"),)

    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    from_submission_id: Mapped[UUID] = mapped_column(
        ForeignKey("vkr_submissions.id", ondelete="CASCADE"), index=True
    )
    to_submission_id: Mapped[UUID] = mapped_column(
        ForeignKey("vkr_submissions.id", ondelete="CASCADE"), index=True
    )
    result: Mapped[dict[str, JsonValue]] = mapped_column(JSONB)


class ComparisonPdfJob(UpdatedAtMixin, Base):
    __tablename__ = "vkr_comparison_pdf_jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'running', 'ready', 'error', 'timeout')", name="status"
        ),
        CheckConstraint("(status = 'ready') = (pdf_sha256 IS NOT NULL)", name="artifact"),
    )

    comparison_id: Mapped[UUID] = mapped_column(
        ForeignKey("vkr_comparisons.id", ondelete="CASCADE"), primary_key=True
    )
    render_version: Mapped[int] = mapped_column(primary_key=True)
    attempt_id: Mapped[UUID] = mapped_column(unique=True)
    status: Mapped[PdfStatus] = mapped_column(String(16))
    started_at: Mapped[datetime | None]
    reason: Mapped[str | None] = mapped_column(String(32))
    compiler_version: Mapped[str | None] = mapped_column(String(128))
    pdf_sha256: Mapped[str | None] = mapped_column(String(64), index=True)
