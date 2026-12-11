"""Выбор и хранение направленной пары отправок."""

import asyncio
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode, request_error
from app.modules.auth.models import User
from app.modules.projects import service as projects
from app.modules.vkr_outline.schemas import VkrOutline
from app.modules.vkr_submissions import pdf_state, service
from app.modules.vkr_submissions.chapter_diff import compare_chapters
from app.modules.vkr_submissions.comparison_schemas import (
    VkrChapterChange,
    VkrComparison,
    VkrComparisonPdf,
    VkrComparisonRequest,
    VkrComparisonSide,
)
from app.modules.vkr_submissions.models import Comparison, Submission, WorkReview
from app.modules.vkr_submissions.snapshot_files import thesis_files

NO_STORE = "private, no-store"


class ComparisonText(BaseModel):
    before: VkrComparisonSide
    after: VkrComparisonSide
    items: list[VkrChapterChange]


def _side(submission: Submission, outline: VkrOutline) -> VkrComparisonSide:
    return VkrComparisonSide(
        submission_id=submission.id,
        number=submission.number,
        source_revision=outline.source_revision,
        outline_incomplete=outline.incomplete,
    )


async def _select_pair(
    session: AsyncSession, project_id: UUID, data: VkrComparisonRequest
) -> tuple[UUID, UUID]:
    old_id, new_id = data.from_submission_id, data.to_submission_id
    if old_id is not None and new_id is not None:
        return old_id, new_id
    if old_id is not None or new_id is not None:
        field = "from_submission_id" if old_id is None else "to_submission_id"
        raise request_error(["body", field], "Выберите обе отправки")
    work = await session.get(WorkReview, project_id)
    if work is None:
        raise AppError(
            ErrorCode.COMPARISON_UNAVAILABLE,
            "Работу ещё не отправляли",
            409,
            {"reason": "no_submissions"},
        )
    if work.latest_reviewed_id is None:
        raise AppError(
            ErrorCode.COMPARISON_UNAVAILABLE,
            "Проверенной отправки пока нет. Выберите две отправки",
            409,
            {"reason": "no_reviewed_submission"},
        )
    return work.latest_reviewed_id, work.latest_submitted_id


def _outline_paths(outline: VkrOutline) -> set[str]:
    return {
        span.path for section in outline.sections for span in (section.heading, *section.ranges)
    }


async def _lookup(
    session: AsyncSession, project_id: UUID, old_id: UUID, new_id: UUID
) -> Comparison | None:
    return await session.scalar(
        select(Comparison).where(
            Comparison.project_id == project_id,
            Comparison.from_submission_id == old_id,
            Comparison.to_submission_id == new_id,
        )
    )


async def compare(
    session: AsyncSession, project_id: UUID, user: User, data: VkrComparisonRequest
) -> tuple[Comparison, UUID | None]:
    await service.check_access(session, project_id, user)
    old_id, new_id = await _select_pair(session, project_id, data)
    before = await service.find_submission(session, project_id, old_id)
    after = (
        before if old_id == new_id else await service.find_submission(session, project_id, new_id)
    )
    cached = await _lookup(session, project_id, old_id, new_id)
    if cached is not None:
        # Готовый PDF остаётся артефактом пары после обновления компилятора.
        if await pdf_state.get(session, cached.id) is not None or old_id == new_id:
            return cached, None
        await projects.lock_snapshot_revision(session, project_id)
        await service.check_access(session, project_id, user, lock=True)
        attempt = await pdf_state.initial_attempt(session, cached)
        await session.commit()
        return cached, attempt

    old_outline = VkrOutline.model_validate(before.outline)
    new_outline = old_outline if old_id == new_id else VkrOutline.model_validate(after.outline)
    items = []
    if old_id != new_id:
        old_files = await thesis_files(session, old_id, _outline_paths(old_outline))
        new_files = await thesis_files(session, new_id, _outline_paths(new_outline))
        # Не держим соединение с базой на время сравнения строк.
        await session.commit()
        items = await asyncio.to_thread(
            compare_chapters, old_outline, new_outline, old_files, new_files
        )
    result = ComparisonText(
        before=_side(before, old_outline), after=_side(after, new_outline), items=items
    )
    result_data = await asyncio.to_thread(result.model_dump, mode="json")

    # Короткая блокировка синхронизирует запись пары с отвязкой и удалением проекта.
    await projects.lock_snapshot_revision(session, project_id)
    await service.check_access(session, project_id, user, lock=True)
    saved = await _lookup(session, project_id, old_id, new_id)
    if saved is None:
        saved = Comparison(
            project_id=project_id,
            from_submission_id=old_id,
            to_submission_id=new_id,
            result=result_data,
        )
        session.add(saved)
        await session.flush()
    attempt = await pdf_state.initial_attempt(session, saved)
    await session.commit()
    return saved, attempt


async def get(
    session: AsyncSession, project_id: UUID, comparison_id: UUID, user: User, *, lock: bool = False
) -> Comparison:
    await service.check_access(session, project_id, user, lock=lock)
    saved = await session.scalar(
        select(Comparison).where(
            Comparison.project_id == project_id, Comparison.id == comparison_id
        )
    )
    if saved is None:
        raise AppError(ErrorCode.NOT_FOUND, "Сравнение ВКР не найдено", 404)
    await service.find_submission(session, project_id, saved.from_submission_id)
    if saved.to_submission_id != saved.from_submission_id:
        await service.find_submission(session, project_id, saved.to_submission_id)
    return saved


def output(saved: Comparison, pdf: VkrComparisonPdf) -> VkrComparison:
    text = ComparisonText.model_validate(saved.result)
    return VkrComparison(
        id=saved.id,
        before=text.before,
        after=text.after,
        items=text.items,
        pdf=pdf,
    )
