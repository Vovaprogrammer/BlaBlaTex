"""Решения руководителя по последней отправке и отметки проверенных глав."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.events import EventPublisher
from app.modules.auth.models import User
from app.modules.projects import service as projects
from app.modules.vkr_activity import service as activity
from app.modules.vkr_outline.schemas import VkrOutline
from app.modules.vkr_submissions import review_state, service
from app.modules.vkr_submissions.models import (
    ChapterReview,
    Submission,
    SubmissionReview,
    WorkReview,
)
from app.modules.vkr_submissions.schemas import (
    VkrChapterReview,
    VkrReviewRequest,
    VkrSubmissionDecision,
)
from app.modules.vkr_supervision.links import active_link


async def _check_link(
    session: AsyncSession, project_id: UUID, user: User, link_id: UUID, *, lock: bool = False
) -> None:
    if user.role != "teacher":
        raise service.not_found()
    link = await active_link(session, project_id, lock=lock)
    if link is None or link.id != link_id or link.supervisor_id != user.id:
        raise service.not_found()


async def _target(
    session: AsyncSession, project_id: UUID, sid: UUID, user: User, link_id: UUID
) -> tuple[Submission, WorkReview]:
    await _check_link(session, project_id, user, link_id)
    await projects.lock_snapshot_revision(session, project_id)
    await _check_link(session, project_id, user, link_id, lock=True)
    submission = await service.find_submission(session, project_id, sid)
    work = await session.get(WorkReview, project_id)
    assert work is not None
    return submission, work


def _require_latest(work: WorkReview, sid: UUID) -> None:
    if work.latest_submitted_id != sid:
        raise AppError(
            ErrorCode.REVIEW_CONFLICT,
            "Есть более новая отправка. Откройте её для проверки",
            409,
            {"latest_submitted_id": str(work.latest_submitted_id)},
        )


def _decision(saved: SubmissionReview) -> VkrSubmissionDecision:
    return VkrSubmissionDecision(
        submission_id=saved.submission_id, decision=saved.decision, reviewed_at=saved.created_at
    )


async def decide(
    session: AsyncSession,
    project_id: UUID,
    sid: UUID,
    user: User,
    data: VkrReviewRequest,
    events: EventPublisher,
) -> VkrSubmissionDecision:
    _, work = await _target(session, project_id, sid, user, data.link_id)
    existing = await session.get(SubmissionReview, sid)
    if existing is not None:
        if existing.decision == data.decision:
            return _decision(existing)
        raise AppError(ErrorCode.REVIEW_CONFLICT, "Решение по этой версии уже записано", 409)
    _require_latest(work, sid)

    saved = SubmissionReview(submission_id=sid, link_id=data.link_id, decision=data.decision)
    session.add(saved)
    work.latest_reviewed_id = sid
    if data.decision == "accepted":
        work.accepted_submission_id = sid
    await session.flush()
    result = _decision(saved)
    await activity.commit_event(session, events, project_id, "statuses", user.id)
    return result


async def mark_ok(
    session: AsyncSession,
    project_id: UUID,
    sid: UUID,
    section_id: str,
    user: User,
    link_id: UUID,
    events: EventPublisher,
) -> VkrChapterReview:
    submission, work = await _target(session, project_id, sid, user, link_id)
    existing = await session.get(ChapterReview, (sid, section_id))
    if existing is None:
        _require_latest(work, sid)
        outline = VkrOutline.model_validate(submission.outline)
        chapter = (await review_state.revisions(session, submission, outline)).get(section_id)
        if chapter is None:
            raise AppError(ErrorCode.NOT_FOUND, "Глава в этой отправке не найдена", 404)
        session.add(
            ChapterReview(
                submission_id=sid,
                section_id=section_id,
                link_id=link_id,
                identity=chapter.identity,
                digest=chapter.digest,
            )
        )
        await activity.commit_event(session, events, project_id, "statuses", user.id)
    return VkrChapterReview(
        section_id=section_id,
        state="ok",
        reviewed_submission_id=sid,
        reviewed_section_id=section_id,
    )
