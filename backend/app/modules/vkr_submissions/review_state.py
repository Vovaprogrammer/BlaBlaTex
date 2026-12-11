"""Хранение указателей и чтение результатов проверки ВКР."""

import asyncio
from collections.abc import Collection
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.projects.paths import DEFENSE_PATHS
from app.modules.vkr_outline.schemas import VkrOutline
from app.modules.vkr_proposals.snapshot import SnapshotFile
from app.modules.vkr_submissions.chapters import ChapterRevision, chapter_revisions
from app.modules.vkr_submissions.models import (
    ChapterReview,
    Submission,
    SubmissionFile,
    SubmissionReview,
    WorkReview,
)
from app.modules.vkr_submissions.schemas import VkrChapterReview, VkrReviewSummary, WorkStatus


async def note_submission(session: AsyncSession, submission: Submission) -> None:
    """Обновляет указатель под блокировкой проекта, в транзакции отправки."""
    work = await session.get(WorkReview, submission.project_id)
    if work is None:
        session.add(WorkReview(project_id=submission.project_id, latest_submitted_id=submission.id))
    else:
        work.latest_submitted_id = submission.id


async def summaries(
    session: AsyncSession, project_ids: Collection[UUID]
) -> dict[UUID, VkrReviewSummary]:
    if not project_ids:
        return {}
    rows = await session.execute(
        select(WorkReview, Submission.created_at, SubmissionReview.decision)
        .join(Submission, Submission.id == WorkReview.latest_submitted_id)
        .outerjoin(
            SubmissionReview, SubmissionReview.submission_id == WorkReview.latest_reviewed_id
        )
        .where(WorkReview.project_id.in_(project_ids))
    )
    result = {}
    for work, submitted_at, decision in rows:
        pending = work.latest_submitted_id != work.latest_reviewed_id
        status: WorkStatus = "in_review"
        if decision == "accepted":
            status = "accepted"
        elif not pending and decision == "needs_revision":
            status = "needs_revision"
        result[work.project_id] = VkrReviewSummary(
            status=status,
            latest_submitted_id=work.latest_submitted_id,
            latest_reviewed_id=work.latest_reviewed_id,
            accepted_submission_id=work.accepted_submission_id,
            latest_submitted_at=submitted_at,
            has_unreviewed_submission=pending,
        )
    return result


async def revisions(
    session: AsyncSession, submission: Submission, outline: VkrOutline
) -> dict[str, ChapterRevision]:
    if submission.chapter_revisions is not None:
        return {
            section_id: ChapterRevision.model_validate(data)
            for section_id, data in submission.chapter_revisions.items()
        }
    # Отправки до миграции результатов проверки. Исходники читаем из самой отправки.
    rows = await session.execute(
        select(SubmissionFile.path, SubmissionFile.data).where(
            SubmissionFile.submission_id == submission.id,
            SubmissionFile.path.not_in(DEFENSE_PATHS),
        )
    )
    files = {path: SnapshotFile.model_validate(data) for path, data in rows}
    return await asyncio.to_thread(chapter_revisions, outline, files)


async def chapter_states(
    session: AsyncSession, submission: Submission, outline: VkrOutline
) -> list[VkrChapterReview]:
    if not outline.sections:
        return []
    chapters = await revisions(session, submission, outline)
    keys = {chapter.identity for chapter in chapters.values() if chapter.identity is not None}
    marks = await session.scalars(
        select(ChapterReview)
        .join(Submission, Submission.id == ChapterReview.submission_id)
        .where(
            Submission.project_id == submission.project_id,
            Submission.number <= submission.number,
            or_(ChapterReview.submission_id == submission.id, ChapterReview.identity.in_(keys)),
        )
        .order_by(Submission.number.desc())
    )
    exact = {}
    previous = {}
    for mark in marks:
        if mark.submission_id == submission.id:
            exact[mark.section_id] = mark
        elif mark.identity is not None:
            previous.setdefault(mark.identity, mark)

    result = []
    for section in outline.sections:
        section_id = section.section_id
        chapter = chapters[section_id]
        checked = exact.get(section_id) or previous.get(chapter.identity)
        if checked is None:
            result.append(VkrChapterReview(section_id=section_id, state="unreviewed"))
        else:
            result.append(
                VkrChapterReview(
                    section_id=section_id,
                    state="ok" if checked.digest == chapter.digest else "changed",
                    reviewed_submission_id=checked.submission_id,
                    reviewed_section_id=checked.section_id,
                )
            )
    return result
