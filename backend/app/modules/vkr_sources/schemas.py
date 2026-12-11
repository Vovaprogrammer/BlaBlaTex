"""Записи библиотеки источников и способы добавления (архитектура §9.1)."""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.core.text import NoNul
from app.modules.projects.schemas import ProjectPath

SourceKind = Literal["book", "article", "standard", "law", "thesis", "website"]
Catalog = Literal["crossref", "openalex"]
SourceMethod = Literal["manual", "crossref", "openalex", "website", "pdf"]
CatalogQueryKind = Literal["doi", "isbn", "title"]
Title = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500), NoNul
]
ShortText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=250), NoNul
]
SourceUrl = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2048), NoNul
]


class VkrSourceRecord(BaseModel):
    """Библиографические поля: неизвестные поля можно оставить пустыми."""

    model_config = ConfigDict(extra="forbid")

    kind: SourceKind
    title: Title
    authors: list[ShortText] = Field(default_factory=list, max_length=30)
    year: int | None = Field(default=None, ge=1, le=9999)
    publication: ShortText | None = None
    publisher: ShortText | None = None
    volume: ShortText | None = None
    issue: ShortText | None = None
    pages: ShortText | None = None
    doi: ShortText | None = None
    isbn: ShortText | None = None
    url: SourceUrl | None = None
    accessed_on: date | None = None


class VkrManualSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: Literal["manual"]
    record: VkrSourceRecord


class VkrCatalogSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: Catalog
    external_id: ShortText


class VkrWebsiteSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: Literal["website"]
    url: SourceUrl


class VkrPdfSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: Literal["pdf"]
    path: ProjectPath
    version: int = Field(ge=1)


VkrSourceInput = Annotated[
    VkrManualSource | VkrCatalogSource | VkrWebsiteSource | VkrPdfSource,
    Field(discriminator="method"),
]
VkrSourceLookup = Annotated[
    VkrCatalogSource | VkrWebsiteSource | VkrPdfSource,
    Field(discriminator="method"),
]


class VkrSourceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: VkrSourceInput
    pdf_path: ProjectPath | None = None


class VkrSourcePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    record: VkrSourceRecord | None = None
    pdf_path: ProjectPath | None = None


class VkrSourcePdf(BaseModel):
    file_id: UUID
    path: str
    version: int
    status: Literal["pending", "ready", "failed", "stale"]


class VkrSourceCandidate(BaseModel):
    method: SourceMethod
    external_id: str | None = None
    record: VkrSourceRecord
    needs_review: bool


class VkrSourceOut(VkrSourceCandidate):
    id: UUID
    cite_key: str
    pdf: VkrSourcePdf | None = None


class VkrSourceList(BaseModel):
    items: list[VkrSourceOut]


class VkrCatalogResult(BaseModel):
    items: list[VkrSourceCandidate]
    unavailable: list[Catalog]
