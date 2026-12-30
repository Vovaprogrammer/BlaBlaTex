"""Ограничение материалов текущим разделом плана."""

from typing import Any

from app.modules.projects.schemas import FileInfo
from app.modules.projects.tools import (
    DEFAULT_MATERIAL_LIMIT,
    DEFAULT_MAX_RESULTS,
    FileText,
    FilteredSearch,
    ImageData,
    MaterialInfo,
    MaterialText,
    ProjectTools,
    SearchHit,
    ToolError,
    ToolErrorCode,
)


class SectionMaterials:
    """Делегирует операции проекта, ограничивая каналы чтения материалов."""

    def __init__(self, tools: ProjectTools, allowed: list[str]) -> None:
        self._tools = tools
        self._allowed = frozenset(allowed)

    def __getattr__(self, name: str) -> Any:
        # Прочие методы точно делегируются реализации ProjectTools без изменения договора.
        return getattr(self._tools, name)

    def _check(self, path: str) -> None:
        if path not in self._allowed:
            raise ToolError(ToolErrorCode.FORBIDDEN, "Материал не назначен этому разделу.")

    async def list_materials(self) -> list[MaterialInfo]:
        return [item for item in await self._tools.list_materials() if item.path in self._allowed]

    async def read_material(
        self, path: str, offset: int = 0, limit: int = DEFAULT_MATERIAL_LIMIT
    ) -> MaterialText:
        self._check(path)
        return await self._tools.read_material(path, offset, min(limit, DEFAULT_MATERIAL_LIMIT))

    async def get_image(self, path: str) -> ImageData:
        self._check(path)
        return await self._tools.get_image(path)

    async def list_files(self) -> list[FileInfo]:
        return [
            item
            for item in await self._tools.list_files()
            if not item.path.startswith("materials/") or item.path in self._allowed
        ]

    async def read_file(
        self, path: str, start_line: int | None = None, end_line: int | None = None
    ) -> FileText:
        if path.startswith("materials/"):
            # Материалы читаются только через постраничный read_material.
            raise ToolError(ToolErrorCode.FORBIDDEN, "Материалы читайте через read_material.")
        return await self._tools.read_file(path, start_line, end_line)

    async def search(self, query: str, max_results: int = DEFAULT_MAX_RESULTS) -> list[SearchHit]:
        def visible(hit: SearchHit) -> bool:
            return not hit.path.startswith("materials/")

        if isinstance(self._tools, FilteredSearch):
            return await self._tools.search_filtered(query, max_results, visible)

        # У реализаций только с базовым search нет смещения для следующей страницы.
        limit = max_results
        while True:
            hits = await self._tools.search(query, limit)
            results = [hit for hit in hits if visible(hit)]
            if len(results) >= max_results or len(hits) < limit:
                return results[:max_results]
            limit *= 2
