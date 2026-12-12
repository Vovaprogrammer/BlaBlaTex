"""Профиль руководителя, код и привязка к ВКР."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, StringConstraints

from app.core.text import NoNul
from app.modules.vkr_activity.schemas import VkrActivity
from app.modules.vkr_submissions.schemas import VkrReviewSummary

PROFILE_TEXT_MAX_LENGTH = 200

ProfileText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=PROFILE_TEXT_MAX_LENGTH),
    NoNul,
]
CodeText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64), NoNul
]


class SupervisorProfile(BaseModel):
    full_name: ProfileText
    position: ProfileText
    degree: ProfileText | None = None
    department: ProfileText


class SupervisorSettings(BaseModel):
    profile: SupervisorProfile | None
    code: str | None


class SupervisorCode(BaseModel):
    code: str


class SupervisorPreviewRequest(BaseModel):
    code: CodeText


class SupervisorPreview(BaseModel):
    profile: SupervisorProfile
    preview_id: UUID
    expires_at: datetime


class SupervisorConfirmation(BaseModel):
    preview_id: UUID


class SupervisorLink(BaseModel):
    link_id: UUID
    profile: SupervisorProfile


class SupervisedProject(VkrReviewSummary):
    link_id: UUID
    project_id: UUID
    title: str
    student_full_name: str
    student_group: str
    activity: VkrActivity


class SupervisedProjects(BaseModel):
    items: list[SupervisedProject]
    has_more: bool
