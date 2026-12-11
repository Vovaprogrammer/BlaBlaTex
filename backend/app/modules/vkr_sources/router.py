"""HTTP библиотеки источников ВКР."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Query, Request

from app.core.config import Settings
from app.core.db import DbSession
from app.core.errors import ErrorResponse, request_error
from app.core.events import EventsDep
from app.core.ratelimit import RateLimiterDep
from app.modules.projects.dependencies import BrowserOwnedProject, OwnedProject
from app.modules.vkr_sources import catalog, resolution, service
from app.modules.vkr_sources.schemas import (
    CatalogQueryKind,
    VkrCatalogResult,
    VkrManualSource,
    VkrPdfSource,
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
    request: Request,
    project: OwnedProject,
    session: DbSession,
    limiter: RateLimiterDep,
    query: Annotated[str, Query(min_length=1, max_length=250)],
    by: CatalogQueryKind = "title",
    limit: Annotated[int, Query(ge=1, le=20)] = 10,
) -> VkrCatalogResult:
    """Поиск в Crossref и OpenAlex по DOI, ISBN или названию."""
    service.require_vkr(project)
    owner_id = project.owner_id
    await session.close()
    await resolution.check_source_lookup(limiter, owner_id)
    settings: Settings = request.app.state.settings
    async with catalog.http_client() as http:
        return await catalog.CatalogClient(http, settings).search(query, by, limit)


@router.post("/resolve", responses=UNAVAILABLE)
async def resolve_source(
    request: Request,
    project: BrowserOwnedProject,
    session: DbSession,
    limiter: RateLimiterDep,
    data: Annotated[VkrSourceLookup, Body()],
) -> VkrSourceCandidate:
    """Предпросмотр записи из каталога, с сайта или из PDF."""
    return await resolution.resolve_source(
        session, project, request.app.state.settings, limiter, data
    )


@router.post("", responses=UNAVAILABLE)
async def add_source(
    request: Request,
    project: BrowserOwnedProject,
    session: DbSession,
    events: EventsDep,
    limiter: RateLimiterDep,
    data: VkrSourceCreate,
) -> VkrSourceOut:
    """Добавляет подтверждённую запись или возвращает существующую."""
    pdf_path, pdf_version = data.pdf_path, None
    if isinstance(data.source, VkrPdfSource):
        if pdf_path is not None and pdf_path != data.source.path:
            raise request_error(["body", "pdf_path"], "Для этой записи укажите тот же PDF")
        pdf_path, pdf_version = data.source.path, data.source.version
    if isinstance(data.source, VkrManualSource):
        candidate = VkrSourceCandidate(
            method="manual", record=data.source.record, needs_review=True
        )
    else:
        candidate = await resolution.resolve_source(
            session, project, request.app.state.settings, limiter, data.source
        )
    return await service.add_source(
        session, project, events, candidate, pdf_path, expected_pdf_version=pdf_version
    )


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
