"""Место замечания в отправке и его положение в другой редакции."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.core.text import NoNul
from app.modules.vkr_submissions.schemas import SubmittedDocument

Message = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=10000), NoNul
]
Quote = Annotated[
    str, StringConstraints(min_length=1, max_length=2000, pattern=r"^[^\r\n]+$"), NoNul
]


class Work(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["work"]


class Chapter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["chapter"]
    section_id: Annotated[str, Field(min_length=1, max_length=255), NoNul]


class PdfPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["pdf", "figure", "table", "slide"]
    page: int = Field(ge=1, le=100000)
    x: float = Field(ge=0, le=14400)
    y: float = Field(ge=0, le=14400)
    quote: Quote | None = None

    @property
    def document(self) -> SubmittedDocument:
        return "slides" if self.kind == "slide" else "main"


Target = Annotated[Work | Chapter | PdfPoint, Field(discriminator="kind")]


class CreateComment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    link_id: UUID
    submission_id: UUID
    text: Message
    target: Target
    suggestion: Message | None = None


class Fragment(BaseModel):
    file_id: UUID
    path: str
    line: int
    version: int
    phrase: str
    unique: bool
    inside_left: bool = False
    inside_right: bool = False


class Anchor(BaseModel):
    target: Target
    section_id: str | None = None
    fragment: Fragment | None = None


class Position(BaseModel):
    state: Literal["unmapped", "unchanged", "moved", "changed", "ambiguous", "missing"]
    path: str | None = None
    line: int | None = None
    version: int | None = None


CommentStatus = Literal["open", "fixed", "closed"]


class CommentAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    link_id: UUID | None = None


class AddReply(CommentAction):
    text: Message


class SetStatus(CommentAction):
    status: CommentStatus


class ApplySuggestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    confirm: Literal[True]


class Applied(BaseModel):
    changeset_id: UUID


class ReplyOut(BaseModel):
    id: UUID
    created_at: datetime
    text: str
    by_supervisor: bool
    author_deleted: bool


class CommentOut(BaseModel):
    id: UUID
    created_at: datetime
    submission_id: UUID
    author_deleted: bool
    text: str
    suggestion: str | None
    status: CommentStatus
    target: Target
    section_id: str | None
    latest_submission_id: UUID
    submitted: Position
    draft: Position | None
    can_apply: bool


class CommentDetail(CommentOut):
    replies: list[ReplyOut]


class CommentPage(BaseModel):
    items: list[CommentOut]
    has_more: bool
