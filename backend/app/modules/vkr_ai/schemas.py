"""Запросы к серверным снимкам и состояние личного задания."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.core.events import VkrProposalStatus
from app.modules.vkr_ai.models import Kind


class ChangesSummary(BaseModel, extra="forbid"):
    kind: Literal["changes_summary"]
    comparison_id: UUID


class ChapterSummary(BaseModel, extra="forbid"):
    kind: Literal["chapter_summary"]
    section_id: str = Field(min_length=1, max_length=128)


class ContentReview(BaseModel, extra="forbid"):
    kind: Literal["content_review"]


VkrAiRequest = Annotated[
    ChangesSummary | ChapterSummary | ContentReview, Field(discriminator="kind")
]


class VkrAiJob(BaseModel):
    id: UUID
    kind: Kind
    revision: str
    status: VkrProposalStatus
    queue_position: int | None = Field(default=None, ge=1)
    created_at: datetime
    finished_at: datetime | None
    result: str | None
    error: str | None
