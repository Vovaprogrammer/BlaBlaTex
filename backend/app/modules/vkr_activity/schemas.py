"""Счётчики и отметка просмотра событий проверки ВКР."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel

ActivityKind = Literal["submissions", "comments", "statuses"]


class VkrActivity(BaseModel):
    submissions: int = 0
    comments: int = 0
    statuses: int = 0
    cursor: UUID | None = None


class VkrActivityRead(BaseModel):
    through: UUID
