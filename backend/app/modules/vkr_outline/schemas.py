"""Карта и диапазоны исходников ВКР."""

from __future__ import annotations

from typing import Literal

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
