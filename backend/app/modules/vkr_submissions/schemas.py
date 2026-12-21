"""Контракт отправок ВКР и решений руководителя."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints

from app.core.text import NoNul
from app.modules.vkr_outline.schemas import VkrOutline

SubmittedDocument = Literal["main", "slides"]
ReviewDecision = Literal["needs_revision", "accepted"]
WorkStatus = Literal["not_submitted", "in_review", "needs_revision", "accepted"]


class VkrSubmissionRequest(BaseModel):
    request_id: UUID
    link_id: UUID
    build_id: UUID
    slides_build_id: UUID | None = None
    message: Annotated[str, StringConstraints(max_length=10_000), NoNul] = ""
    focus_section_ids: list[str] = Field(default_factory=list)


class VkrReviewSummary(BaseModel):
    status: WorkStatus = "not_submitted"
    latest_submitted_id: UUID | None = None
    latest_reviewed_id: UUID | None = None
    accepted_submission_id: UUID | None = None
    latest_submitted_at: datetime | None = None
    has_unreviewed_submission: bool = False


class VkrSubmittedPdf(BaseModel):
    document: SubmittedDocument
    build_id: UUID
    filename: str
    pages: int | None


class VkrSubmissionInfo(BaseModel):
    id: UUID
    number: int
    created_at: datetime
    message: str
    pdfs: list[VkrSubmittedPdf]
    decision: ReviewDecision | None = None


class VkrChapterReview(BaseModel):
    section_id: str
    state: Literal["unreviewed", "ok", "changed"]
    reviewed_submission_id: UUID | None = None
    reviewed_section_id: str | None = None


class VkrSubmission(VkrSubmissionInfo):
    outline: VkrOutline
    focus_section_ids: list[str]
    chapters: list[VkrChapterReview]


class VkrSubmissions(BaseModel):
    items: list[VkrSubmissionInfo]
    has_more: bool
    review: VkrReviewSummary


class VkrSubmissionFinding(BaseModel):
    code: str
    level: Literal["error", "warning", "advice"]
    message: str
    file: str | None = None
    line: int | None = None
    blocking: bool = False


class VkrSubmittedChecks(BaseModel):
    document: SubmittedDocument
    build_id: UUID
    findings: list[VkrSubmissionFinding]


class VkrSubmissionReport(BaseModel):
    schema_version: Literal[1] = 1
    source_revision: str
    documents: list[VkrSubmittedChecks]


class VkrChapterOkRequest(BaseModel):
    link_id: UUID


class VkrReviewRequest(BaseModel):
    link_id: UUID
    decision: ReviewDecision


class VkrSubmissionDecision(BaseModel):
    submission_id: UUID
    decision: ReviewDecision
    reviewed_at: datetime
