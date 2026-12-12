"""Схемы черновых предложений ВКР."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.core.events import VkrProposalStatus
from app.modules.builds.schemas import BuildError


class VkrProposalCreate(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    section_id: str | None = Field(default=None, min_length=1, max_length=128)


class VkrProposalInfo(BaseModel):
    id: UUID
    section_id: str | None
    base_revision: int
    status: VkrProposalStatus
    queue_position: int | None = Field(default=None, ge=1)
    created_at: datetime
    finished_at: datetime | None


class VkrProposalList(BaseModel):
    items: list[VkrProposalInfo]
    has_more: bool


class VkrProposalBuild(BaseModel):
    status: Literal["ok", "error", "timeout"]
    pages: int | None
    errors: list[BuildError]
    has_pdf: bool


class VkrProposalHunk(BaseModel):
    id: UUID
    path: str
    start_line: int | None = Field(ge=1)
    before: str | None
    after: str | None
    status: Literal["pending", "accepted", "rejected", "stale"]
    changeset_id: UUID | None


class VkrProposal(VkrProposalInfo):
    summary: str
    error: str | None
    build: VkrProposalBuild | None
    hunks: list[VkrProposalHunk]


class VkrProposalHunkDecision(BaseModel):
    decision: Literal["accept", "reject"]
