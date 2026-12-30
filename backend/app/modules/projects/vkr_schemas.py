"""Титул, черновик задания и подписанные сканы ВКР."""

import re
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field
from pydantic_core import PydanticCustomError

from app.core.text import NoNul

ShortText = Annotated[str, Field(max_length=200), NoNul]
LongText = Annotated[str, Field(max_length=10_000), NoNul]
TopicText = Annotated[str, Field(max_length=2000), NoNul]
QuestionText = Annotated[str, Field(max_length=500), NoNul]
Percent = Annotated[float, Field(strict=True, ge=0, le=100)]


def _calendar_date(value: object) -> object:
    # Pydantic также принимает отметку времени как число; мастер передаёт дату без времени.
    if type(value) is date or (
        isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value)
    ):
        return value
    raise PydanticCustomError("date_parsing", "Ожидается дата в формате ГГГГ-ММ-ДД")


CalendarDate = Annotated[date, BeforeValidator(_calendar_date)]


class VkrConsultant(BaseModel, extra="forbid"):
    full_name: ShortText | None = None
    section: ShortText | None = None


class VkrTitle(BaseModel, extra="forbid"):
    topic: TopicText | None = None
    direction: ShortText | None = None
    profile: ShortText | None = None
    department: ShortText | None = None
    work_form: ShortText | None = None
    supervisor: ShortText | None = None
    reviewer: ShortText | None = None
    department_head: ShortText | None = None
    admitted_on: CalendarDate | None = None
    consultants: list[VkrConsultant] = Field(default_factory=list, max_length=20)


class VkrAssignmentRow(BaseModel, extra="forbid"):
    question: QuestionText | None = None
    volume_percent: Percent | None = None
    due_date: CalendarDate | None = None


class VkrAssignment(BaseModel, extra="forbid"):
    approved_on: CalendarDate | None = None
    order_number: ShortText | None = None
    order_date: CalendarDate | None = None
    initial_data: LongText | None = None
    rows: list[VkrAssignmentRow] = Field(default_factory=list, max_length=50)
    construction: LongText | None = None
    safety_and_environment: LongText | None = None
    economic_justification: LongText | None = None
    graphic_materials: LongText | None = None
    issued_on: CalendarDate | None = None
    due_on: CalendarDate | None = None
    supervisor_workload: Literal["staff", "hourly"] | None = None


class VkrData(BaseModel, extra="forbid"):
    title: VkrTitle = Field(default_factory=VkrTitle)
    assignment: VkrAssignment = Field(default_factory=VkrAssignment)


class VkrDataPatch(BaseModel, extra="forbid"):
    """В переданном разделе меняются только переданные поля; null очищает раздел."""

    title: VkrTitle | None = None
    assignment: VkrAssignment | None = None
    expected_rows: list[VkrAssignmentRow] | None = Field(
        default=None,
        max_length=50,
        description="Исходные строки при замене rows или сбросе задания",
    )
    expected_consultants: list[VkrConsultant] | None = Field(
        default=None,
        max_length=20,
        description="Исходные консультанты при замене списка или сбросе титула",
    )


ScanSlot = Literal["title", "assignment", "supervisor_review", "review"]
ScanMime = Literal["application/pdf", "image/png", "image/jpeg"]


class VkrScanOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    slot: ScanSlot
    filename: str
    mime: ScanMime
    size: int = Field(description="Размер скана в байтах")
    updated_at: datetime


class VkrScanList(BaseModel):
    items: list[VkrScanOut]
