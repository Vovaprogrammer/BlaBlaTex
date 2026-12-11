"""HTTP библиотеки источников ВКР."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Query

from app.core.errors import ErrorResponse, not_implemented
from app.modules.projects.dependencies import BrowserOwnedProject, OwnedProject
from app.modules.vkr_sources.schemas import (
    CatalogQueryKind,
    VkrCatalogResult,
    VkrSourceCandidate,
    VkrSourceCreate,
    VkrSourceList,
    VkrSourceLookup,
    VkrSourceOut,
    VkrSourcePatch,
)

UNAVAILABLE = {503: {"model": ErrorResponse, "description": "Сетевой источник недоступен"}}

router = APIRouter(prefix="/projects/{pid}/vkr/sources", tags=["vkr"])


@router.get("")
async def list_sources(project: OwnedProject) -> VkrSourceList:
    """Библиотека проекта."""
    raise not_implemented()


@router.get("/catalog", responses=UNAVAILABLE)
async def search_sources(
    project: OwnedProject,
    query: Annotated[str, Query(min_length=1, max_length=250)],
    by: CatalogQueryKind = "title",
    limit: Annotated[int, Query(ge=1, le=20)] = 10,
) -> VkrCatalogResult:
    """Поиск в Crossref и OpenAlex по DOI, ISBN или названию."""
    raise not_implemented()


@router.post("/resolve", responses=UNAVAILABLE)
async def resolve_source(
    project: BrowserOwnedProject,
    data: Annotated[VkrSourceLookup, Body()],
) -> VkrSourceCandidate:
    """Предпросмотр записи из каталога, с сайта или из PDF."""
    raise not_implemented()


@router.post("", responses=UNAVAILABLE)
async def add_source(project: BrowserOwnedProject, data: VkrSourceCreate) -> VkrSourceOut:
    """Добавляет подтверждённую запись или возвращает существующую."""
    raise not_implemented()


@router.get("/{source_id}")
async def get_source(project: OwnedProject, source_id: UUID) -> VkrSourceOut:
    """Запись библиотеки по идентификатору."""
    raise not_implemented()


@router.patch("/{source_id}")
async def update_source(
    project: BrowserOwnedProject, source_id: UUID, data: VkrSourcePatch
) -> VkrSourceOut:
    """Заменяет библиографические поля или связь с PDF."""
    raise not_implemented()


@router.delete("/{source_id}", status_code=204)
async def delete_source(project: BrowserOwnedProject, source_id: UUID) -> None:
    """Удаляет запись библиотеки."""
    raise not_implemented()
