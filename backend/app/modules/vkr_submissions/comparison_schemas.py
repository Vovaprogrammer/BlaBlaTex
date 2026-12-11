"""Контракт сравнения двух отправок ВКР."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from app.modules.vkr_outline.schemas import SourceRange


class VkrComparisonRequest(BaseModel):
    from_submission_id: UUID | None = None
    to_submission_id: UUID | None = None


class VkrComparisonRetry(BaseModel):
    attempt_id: UUID


class VkrComparisonSide(BaseModel):
    submission_id: UUID
    number: int
    source_revision: str
    outline_incomplete: bool


class VkrComparisonChapter(BaseModel):
    section_id: str
    title: str
    position: int
    heading: SourceRange


class VkrComparisonFragment(SourceRange):
    text: str


class VkrComparisonHunk(BaseModel):
    kind: Literal["insert", "delete", "replace"]
    before: list[VkrComparisonFragment]
    after: list[VkrComparisonFragment]


ChapterChange = Literal["added", "removed", "edited", "renamed", "reordered", "path_changed"]


class VkrChapterChange(BaseModel):
    before: VkrComparisonChapter | None
    after: VkrComparisonChapter | None
    changes: list[ChapterChange]
    ambiguous_match: bool
    hunks: list[VkrComparisonHunk]


PdfStatus = Literal["not_needed", "queued", "running", "ready", "error", "timeout"]


class VkrComparisonPdf(BaseModel):
    status: PdfStatus
    attempt_id: UUID | None
    download_url: str | None
    reason: str | None
    message: str | None


class VkrComparison(BaseModel):
    id: UUID
    before: VkrComparisonSide
    after: VkrComparisonSide
    items: list[VkrChapterChange]
    pdf: VkrComparisonPdf
