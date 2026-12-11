"""HTTP библиотеки источников ВКР."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Query

from app.core.db import DbSession
from app.core.errors import ErrorResponse, not_implemented
from app.core.events import EventsDep
from app.modules.projects.dependencies import BrowserOwnedProject, OwnedProject
from app.modules.vkr_sources import service
from app.modules.vkr_sources.schemas import (
    CatalogQueryKind,
    VkrCatalogResult,
    VkrManualSource,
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
async def list_sources(project: OwnedProject, session: DbSession) -> VkrSourceList:
    """Библиотека проекта."""
    return await service.list_sources(session, project)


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
async def add_source(
    project: BrowserOwnedProject, session: DbSession, events: EventsDep, data: VkrSourceCreate
) -> VkrSourceOut:
    """Добавляет подтверждённую запись или возвращает существующую."""
    if not isinstance(data.source, VkrManualSource):
        raise not_implemented()
    candidate = VkrSourceCandidate(method="manual", record=data.source.record, needs_review=True)
    return await service.add_source(session, project, events, candidate, data.pdf_path)


@router.get("/{source_id}")
async def get_source(project: OwnedProject, session: DbSession, source_id: UUID) -> VkrSourceOut:
    """Запись библиотеки по идентификатору."""
    return await service.get_source(session, project, source_id)


@router.patch("/{source_id}")
async def update_source(
    project: BrowserOwnedProject,
    session: DbSession,
    events: EventsDep,
    source_id: UUID,
    data: VkrSourcePatch,
) -> VkrSourceOut:
    """Заменяет библиографические поля или связь с PDF."""
    return await service.update_source(session, project, events, source_id, data)


@router.delete("/{source_id}", status_code=204)
async def delete_source(
    project: BrowserOwnedProject, session: DbSession, events: EventsDep, source_id: UUID
) -> None:
    """Удаляет запись библиотеки."""
    await service.delete_source(session, project, events, source_id)
