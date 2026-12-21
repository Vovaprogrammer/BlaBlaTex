"""Поиск по диапазонам карты из того же снимка, что и исходный текст."""

from collections import defaultdict
from collections.abc import Iterator, Mapping

from app.core.errors import AppError, ErrorCode
from app.modules.projects.tools import SearchHit, check_search, search_texts
from app.modules.vkr_outline.index import SourceFile, index_outline
from app.modules.vkr_outline.schemas import (
    OutlineSection,
    SearchLocation,
    VkrOutline,
    VkrSearchHit,
    VkrSearchOut,
)

MAX_VKR_SEARCH_RESULTS = 200


def sections_in_order(sections: list[OutlineSection]) -> Iterator[OutlineSection]:
    for section in sections:
        yield section
        yield from sections_in_order(section.children)


def find_section(outline: VkrOutline, section_id: str) -> OutlineSection:
    for section in sections_in_order(outline.sections):
        if section.section_id == section_id:
            return section
    raise AppError(ErrorCode.NOT_FOUND, "Раздел в этой редакции карты не найден.", 404)


def search_outline(
    main: str,
    files: Mapping[str, SourceFile],
    query: str,
    max_results: int,
    *,
    section_id: str | None = None,
    source_revision: str | None = None,
    snapshot_revision: str | None = None,
) -> VkrSearchOut:
    check_search(query, max_results)
    if max_results > MAX_VKR_SEARCH_RESULTS:
        raise AppError(ErrorCode.VALIDATION_ERROR, "Можно вернуть не больше 200 совпадений.", 422)
    if (section_id is None) != (source_revision is None):
        raise AppError(ErrorCode.VALIDATION_ERROR, "Укажите раздел и редакцию карты вместе.", 422)
    outline = index_outline(main, files, snapshot_revision=snapshot_revision)
    if source_revision is not None and source_revision != outline.source_revision:
        raise AppError(ErrorCode.NOT_FOUND, "Редакция карты изменилась. Обновите карту.", 404)
    section = find_section(outline, section_id) if section_id is not None else None
    selected_ids = (
        {node.section_id for node in sections_in_order([section])} if section is not None else None
    )
    by_path: dict[str, list[SearchLocation]] = defaultdict(list)
    for chapter in outline.sections:
        for node in sections_in_order([chapter]):
            if selected_ids is not None and node.section_id not in selected_ids:
                continue
            for source_range in node.own_ranges:
                by_path[source_range.path].append(
                    SearchLocation(
                        chapter_id=chapter.section_id,
                        section_id=node.section_id,
                        source=source_range,
                    )
                )

    def locations(hit: SearchHit) -> list[SearchLocation]:
        return [
            location
            for location in by_path[hit.path]
            if location.source.start_line <= hit.line <= location.source.end_line
        ]

    hits = search_texts(
        ((path, files[path].content) for path in by_path),
        query,
        max_results,
        include=lambda hit: bool(locations(hit)),
    )
    return VkrSearchOut(
        source_revision=outline.source_revision,
        items=[
            VkrSearchHit(
                path=hit.path, line=hit.line, snippet=hit.snippet, locations=locations(hit)
            )
            for hit in hits
        ],
    )
