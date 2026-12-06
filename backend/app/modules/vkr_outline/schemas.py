"""Карта и диапазоны исходников ВКР."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

HeadingKind = Literal["chapter", "section", "subsection", "subsubsection"]


class SourceRange(BaseModel):
    path: str
    start_line: int
    end_line: int
    version: int


class Caption(BaseModel):
    kind: Literal["figure", "table"]
    text: str
    source: SourceRange


class OutlineSection(BaseModel):
    section_id: str
    kind: HeadingKind
    title: str
    heading: SourceRange
    ranges: list[SourceRange]
    own_ranges: list[SourceRange] = Field(default_factory=list, exclude=True)
    captions: list[Caption] = Field(default_factory=list)
    opening_sentences: list[str] = Field(default_factory=list)
    children: list[OutlineSection] = Field(default_factory=list)


class Introduction(BaseModel):
    goal: str | None = None
    tasks: list[str] = Field(default_factory=list)


class VkrOutline(BaseModel):
    source_revision: str
    sections: list[OutlineSection]
    introduction: Introduction
    incomplete: bool = False


class SearchLocation(BaseModel):
    chapter_id: str
    section_id: str
    source: SourceRange


class VkrSearchHit(BaseModel):
    path: str
    line: int
    snippet: str
    locations: list[SearchLocation]


class VkrSearchOut(BaseModel):
    source_revision: str
    items: list[VkrSearchHit]


class VkrPage(BaseModel):
    build_id: UUID
    document: Literal["main", "electronic"]
    status: Literal["mapped", "stale", "unavailable"]
    first_page: int | None = None
