"""Первая страница раздела в выбранной сборке пояснительной записки."""

import asyncio

from app.core.errors import AppError, ErrorCode
from app.core.storage import Storage
from app.modules.builds.compiler import CompilerClient
from app.modules.builds.models import Build
from app.modules.builds.service import verified_source_page
from app.modules.vkr_outline.schemas import VkrOutline, VkrPage
from app.modules.vkr_outline.search import find_section, sections_in_order

_PAGE_LOOKUP_TIMEOUT_S = 20


async def resolve_page(
    storage: Storage,
    compiler: CompilerClient | None,
    build: Build,
    outline: VkrOutline,
    *,
    section_id: str,
    source_revision: str,
) -> VkrPage:
    if build.document not in ("main", "electronic"):
        raise AppError(ErrorCode.VALIDATION_ERROR, "Выберите PDF пояснительной записки.", 422)
    result = VkrPage(build_id=build.id, document=build.document, status="unavailable")
    if source_revision != outline.source_revision or (
        build.vkr_source_revision is not None
        and build.vkr_source_revision != outline.source_revision
    ):
        result.status = "stale"
        return result

    section = find_section(outline, section_id)
    if build.vkr_source_revision is None:
        return result
    heading = section.heading
    # SyncTeX различает строки, поэтому два заголовка в одной строке неразличимы.
    if any(
        other.section_id != section_id
        and other.heading.path == heading.path
        and heading.start_line <= other.heading.end_line
        and other.heading.start_line <= heading.end_line
        for other in sections_in_order(outline.sections)
    ):
        return result
    try:
        async with asyncio.timeout(_PAGE_LOOKUP_TIMEOUT_S):
            page = await verified_source_page(
                storage,
                compiler,
                build,
                path=heading.path,
                start_line=heading.start_line,
                end_line=heading.end_line,
            )
    except TimeoutError:
        return result
    if page is not None:
        result.status = "mapped"
        result.first_page = page
    return result
