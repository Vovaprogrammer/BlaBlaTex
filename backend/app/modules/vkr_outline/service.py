"""Карта исходников сохранённой редакции ВКР."""

import asyncio

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.modules.projects import service as projects
from app.modules.projects.models import Project
from app.modules.vkr_outline.index import SourceFile, index_outline
from app.modules.vkr_outline.schemas import VkrOutline


async def get_outline(session: AsyncSession, project: Project) -> VkrOutline:
    main, files = await load_sources(session, project)
    await session.close()
    return await asyncio.to_thread(index_outline, main, files)


async def load_sources(
    session: AsyncSession, project: Project
) -> tuple[str, dict[str, SourceFile]]:
    if project.kind != "vkr":
        raise AppError(ErrorCode.VALIDATION_ERROR, "Карта доступна только для проекта ВКР.", 422)
    rows = await projects.list_outline_sources(session, project)
    return project.main_file, {
        path: SourceFile(content, version) for path, content, version in rows
    }
