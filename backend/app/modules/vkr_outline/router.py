"""Карта ВКР для редактора и внешнего клиента."""

import asyncio
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Path, Query, Request

from app.core.db import DbSession
from app.core.errors import AppError, ErrorCode
from app.core.storage import StorageDep
from app.modules.auth.dependencies import CurrentPrincipal
from app.modules.builds import service as builds
from app.modules.builds.dependencies import (
    BUILD_NOT_FOUND_MESSAGE,
    ApiCompiler,
    require_document_access,
    start_synctex_request,
)
from app.modules.projects.dependencies import OwnedProject
from app.modules.projects.tools import DEFAULT_MAX_RESULTS
from app.modules.vkr_outline.index import index_outline
from app.modules.vkr_outline.pdf import resolve_page
from app.modules.vkr_outline.schemas import VkrOutline, VkrPage, VkrSearchOut
from app.modules.vkr_outline.search import MAX_VKR_SEARCH_RESULTS, search_outline
from app.modules.vkr_outline.service import get_outline, load_sources

router = APIRouter(prefix="/projects/{pid}/vkr", tags=["vkr"])


@router.get("/outline")
async def get_vkr_outline(project: OwnedProject, session: DbSession) -> VkrOutline:
    """Оглавление и контекст текущих сохранённых исходников, в том числе до первой сборки."""
    return await get_outline(session, project)


@router.get("/outline/{section_id}/page")
async def get_vkr_page(
    request: Request,
    project: OwnedProject,
    principal: CurrentPrincipal,
    session: DbSession,
    storage: StorageDep,
    compiler: ApiCompiler,
    section_id: Annotated[str, Path(max_length=128)],
    build_id: Annotated[UUID, Query()],
    source_revision: Annotated[str, Query(pattern=r"^[a-f0-9]{64}$")],
) -> VkrPage:
    """Первая физическая страница раздела в выбранном PDF пояснительной записки."""
    build = await builds.get_owned_build(session, build_id, principal.user.id)
    if build is None or build.project_id != project.id:
        raise AppError(ErrorCode.NOT_FOUND, BUILD_NOT_FOUND_MESSAGE, 404)
    require_document_access(build.document, principal)
    main, files = await load_sources(session, project)
    await start_synctex_request(request, principal.user, session)
    outline = await asyncio.to_thread(index_outline, main, files)
    return await resolve_page(
        storage,
        compiler,
        build,
        outline,
        section_id=section_id,
        source_revision=source_revision,
    )


@router.get("/search")
async def search_vkr_sources(
    project: OwnedProject,
    session: DbSession,
    q: Annotated[str, Query(min_length=1)],
    max_results: Annotated[int, Query(ge=1, le=MAX_VKR_SEARCH_RESULTS)] = DEFAULT_MAX_RESULTS,
    section_id: Annotated[str | None, Query(max_length=128)] = None,
    source_revision: Annotated[str | None, Query(pattern=r"^[a-f0-9]{64}$")] = None,
) -> VkrSearchOut:
    """Подстрока в исходниках карты с диапазонами глав и подразделов."""
    main, files = await load_sources(session, project)
    await session.close()
    return await asyncio.to_thread(
        search_outline,
        main,
        files,
        q,
        max_results,
        section_id=section_id,
        source_revision=source_revision,
    )
