"""Предпросмотр из каталога, с сайта или из PDF проекта."""

import re
from pathlib import PurePosixPath
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.core.ratelimit import Limit, RateLimiter
from app.modules.materials import service as materials
from app.modules.projects.models import Project
from app.modules.vkr_sources import catalog, website
from app.modules.vkr_sources.identifiers import DOI_PATTERN, clean_text, normalize_doi
from app.modules.vkr_sources.schemas import (
    VkrCatalogSource,
    VkrPdfSource,
    VkrSourceCandidate,
    VkrSourceLookup,
    VkrSourceRecord,
)
from app.modules.vkr_sources.service import get_pdf, require_vkr

_DOI = re.compile(DOI_PATTERN, re.IGNORECASE)
_MAX_DOI_TEXT = 4000
SOURCE_LOOKUP_LIMIT = Limit(count=30, period_s=5 * 60)


async def check_source_lookup(limiter: RateLimiter, owner_id: UUID) -> None:
    await limiter.check("vkr_source_lookup", str(owner_id), SOURCE_LOOKUP_LIMIT)


def _doi_in_pdf(text: str) -> str | None:
    # Смотрим начало статьи: среди ссылок в её конце есть DOI других публикаций.
    # При нескольких разных DOI не выбираем один за пользователя.
    found = {
        doi
        for match in _DOI.finditer(text[:_MAX_DOI_TEXT])
        if (doi := normalize_doi(match.group().rstrip(".,;:)]>\"'"))) and len(doi) <= 250
    }
    return next(iter(found)) if len(found) == 1 else None


async def _pdf_source(
    session: AsyncSession,
    project: Project,
    settings: Settings,
    limiter: RateLimiter,
    lookup: VkrPdfSource,
) -> VkrSourceCandidate:
    file = await get_pdf(session, project.id, lookup.path, lock_for_read=True)
    if file.version != lookup.version:
        raise AppError(
            ErrorCode.FILE_CONFLICT,
            "PDF изменился. Откройте запись заново",
            412,
            {"current_version": file.version},
        )
    material = await materials.material_text(session, file, offset=0, limit=_MAX_DOI_TEXT)
    doi = _doi_in_pdf(material.text or "")
    title = clean_text(PurePosixPath(file.path).stem) or "PDF"
    # Из транзакции чтения выходим перед ожиданием каталога.
    await session.commit()
    if doi:
        await check_source_lookup(limiter, project.owner_id)
        try:
            async with catalog.http_client() as http:
                matches = await catalog.CatalogClient(http, settings).search(doi, "doi", 1)
        except AppError as error:
            if error.status != 503:
                raise
        else:
            if matches.items:
                candidate = matches.items[0]
                return VkrSourceCandidate(
                    method="pdf",
                    external_id=doi,
                    record=candidate.record,
                    needs_review=candidate.needs_review,
                )
    return VkrSourceCandidate(
        method="pdf",
        needs_review=True,
        record=VkrSourceRecord(kind="article", title=title, doi=doi),
    )


async def resolve_source(
    session: AsyncSession,
    project: Project,
    settings: Settings,
    limiter: RateLimiter,
    lookup: VkrSourceLookup,
) -> VkrSourceCandidate:
    require_vkr(project)
    if isinstance(lookup, VkrPdfSource):
        return await _pdf_source(session, project, settings, limiter, lookup)
    # Право доступа уже проверено в запросе. Сетевой ответ не держит соединение с БД.
    await session.commit()
    await check_source_lookup(limiter, project.owner_id)
    if isinstance(lookup, VkrCatalogSource):
        async with catalog.http_client() as http:
            return await catalog.CatalogClient(http, settings).resolve(lookup)
    return await website.resolve_website(lookup.url)
