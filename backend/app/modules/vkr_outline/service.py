"""Карта исходников сохранённой редакции ВКР."""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.modules.checks.report import MAX_OUTLINE_DEPTH, outline_include_targets
from app.modules.projects import service as projects
from app.modules.projects.models import Project
from app.modules.vkr_outline.index import SourceFile, index_outline, outline_revision
from app.modules.vkr_outline.schemas import VkrOutline

# До четырёх байт на символ в UTF-8. Разбор отдельно ограничивает развёрнутый текст.
_MAX_SOURCE_BYTES = 16_000_000


@dataclass(frozen=True)
class OutlineSources:
    main: str
    files: Mapping[str, SourceFile]
    revision: str

    def index(self) -> VkrOutline:
        return index_outline(self.main, self.files, snapshot_revision=self.revision)


async def get_outline(session: AsyncSession, project: Project) -> VkrOutline:
    sources = await load_sources(session, project)
    await session.close()
    return await asyncio.to_thread(sources.index)


async def load_sources(session: AsyncSession, project: Project) -> OutlineSources:
    if project.kind != "vkr":
        raise AppError(ErrorCode.VALIDATION_ERROR, "Карта доступна только для проекта ВКР.", 422)
    main = project.main_file
    refs = await projects.list_outline_source_refs(session, project)
    revision = outline_revision(main, {path: ref.sha256 for path, ref in refs.items()})
    files: dict[str, SourceFile] = {}
    pending = [main]
    seen = {main}
    remaining = _MAX_SOURCE_BYTES
    missing: set[str] = set()

    for _ in range(MAX_OUTLINE_DEPTH):
        selected: dict[str, int] = {}
        for path in pending:
            ref = refs.get(path)
            if ref is not None and ref.size <= remaining:
                selected[path] = ref.version
                remaining -= ref.size
        if not selected:
            break

        rows = await projects.read_outline_sources(session, project.id, selected)
        loaded = {path: SourceFile(content, version) for path, content, version in rows}
        files.update(loaded)
        missing.update(selected.keys() - loaded.keys())
        pending = await asyncio.to_thread(_next_level, selected, loaded, seen)

    if missing:
        # Частичный снимок после параллельной правки получает свой отпечаток.
        revision = outline_revision(main, {revision: "", **dict.fromkeys(missing, "missing")})
    return OutlineSources(main, files, revision)


def _next_level(
    selected: Mapping[str, int], loaded: Mapping[str, SourceFile], seen: set[str]
) -> list[str]:
    next_level: list[str] = []
    for path in selected:
        # Файл мог измениться между запросом отпечатков и чтением текста.
        file = loaded.get(path)
        if file is None:
            continue
        for target in outline_include_targets(file.content):
            if target not in seen:
                seen.add(target)
                next_level.append(target)
    return next_level
