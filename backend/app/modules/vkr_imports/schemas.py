"""Контракт импорта Word и вставки текста ВКР."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints

from app.core.text import NoNul

ImportStatus = Literal["queued", "running", "ready", "failed", "applied"]
ImportMode = Literal["whole_thesis", "new_chapter", "append_chapter", "replace_chapter"]
SectionId = Annotated[str, Field(min_length=1, max_length=128)]
SectionTitle = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300), NoNul
]
SourceRevision = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class VkrImportInfo(BaseModel):
    import_id: UUID
    status: ImportStatus


class VkrImportIssue(BaseModel):
    code: str
    location: str
    reason: str


class VkrImportCitation(BaseModel):
    number: int
    occurrences: int
    reference: str | None
    cite_key: str | None
    state: Literal["matched", "confirmed", "unresolved", "ambiguous"]


class VkrImportChapter(BaseModel):
    chapter_id: str
    title: str


class VkrImportReport(BaseModel):
    chapters: list[VkrImportChapter]
    paragraphs: int = 0
    lists: int = 0
    highlights: int = 0
    footnotes: int = 0
    illustrations: int = 0
    tables: int = 0
    formulas: int = 0
    citations: list[VkrImportCitation] = Field(default_factory=list)
    issues: list[VkrImportIssue] = Field(default_factory=list)


class VkrImportDetail(VkrImportInfo):
    report: VkrImportReport | None
    error: str | None


class VkrImportText(BaseModel):
    request_id: UUID
    text: Annotated[str, Field(min_length=1, max_length=2_000_000), NoNul]


class VkrImportCitationChoice(BaseModel):
    number: int = Field(ge=1)
    cite_key: str = Field(min_length=1, max_length=128)


class VkrImportPreviewRequest(BaseModel):
    mode: ImportMode
    section_id: SectionId | None = None
    source_revision: SourceRevision | None = None
    source_chapter_id: SectionId | None = None
    title: SectionTitle | None = None
    citations: list[VkrImportCitationChoice] = Field(default_factory=list, max_length=500)


class VkrImportFilePreview(BaseModel):
    path: str
    start_line: int | None
    before: str | None
    after: str | None


class VkrImportImagePreview(BaseModel):
    path: str
    mime: Literal["image/png", "image/jpeg"]
    size: int


class VkrImportPreview(BaseModel):
    preview_id: UUID
    files: list[VkrImportFilePreview]
    images: list[VkrImportImagePreview]
    citations: list[VkrImportCitation]


class VkrImportApplyRequest(BaseModel):
    preview_id: UUID


class VkrImportApplied(BaseModel):
    changeset_id: UUID
