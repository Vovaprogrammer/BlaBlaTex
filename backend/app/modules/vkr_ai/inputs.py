"""Фиксируем только данные действия. Клиент не может подменить текст или ревизию."""

import asyncio
import hashlib
import json
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.modules.auth.models import User
from app.modules.projects import service as projects
from app.modules.vkr_ai.schemas import ChangesSummary, ChapterSummary, ContentReview, VkrAiRequest
from app.modules.vkr_outline import service as outline
from app.modules.vkr_outline.schemas import OutlineSection
from app.modules.vkr_outline.search import find_section, sections_in_order
from app.modules.vkr_submissions import comparison

type Payload = dict[str, JsonValue]


def digest(payload: Payload) -> str:
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def _draft(
    sources: outline.OutlineSources, assignment: JsonValue, data: ChapterSummary | ContentReview
) -> Payload:
    tree = sources.index()
    lines = {path: file.content.split("\n") for path, file in sources.files.items()}

    def fragments(section: OutlineSection, *, with_positions: bool) -> list[JsonValue]:
        return [
            {
                "path": span.path,
                **({"start_line": span.start_line} if with_positions else {}),
                "text": "\n".join(lines[span.path][span.start_line - 1 : span.end_line]),
            }
            for span in section.ranges
        ]

    if isinstance(data, ChapterSummary):
        section = find_section(tree, data.section_id)
        return {"title": section.title, "fragments": fragments(section, with_positions=False)}

    return {
        "assignment": assignment,
        "outline": tree.model_dump(mode="json"),
        "sections": [
            {"section_id": section.section_id, "fragments": fragments(section, with_positions=True)}
            for section in sections_in_order(tree.sections)
            if section.title.strip().casefold() in {"введение", "заключение"}
        ],
    }


async def prepare(session: AsyncSession, pid: UUID, user: User, data: VkrAiRequest) -> Payload:
    if isinstance(data, ChangesSummary):
        saved = await comparison.get(session, pid, data.comparison_id, user)
        # Только вычисленный diff отправок, без чтения файлов рабочего проекта.
        return saved.result
    project = await projects.get_owned_project(session, pid, user.id)
    if project is None or project.kind != "vkr":
        raise AppError(ErrorCode.NOT_FOUND, "Работа ВКР не найдена", 404)
    await projects.lock_snapshot_revision(session, pid)
    sources = await outline.load_sources(session, project)
    assignment = (project.vkr_data or {}).get("assignment", {})
    await session.commit()
    return await asyncio.to_thread(_draft, sources, assignment, data)
