"""Создание задания или чтение результата того же инициатора для того же входа."""

import asyncio
from collections.abc import Awaitable, Callable
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from taskiq.exceptions import SendTaskError

from app.core.config import Settings
from app.core.errors import AppError, ErrorCode, not_implemented
from app.core.events import EventPublisher
from app.modules.auth import service as auth
from app.modules.auth.models import User
from app.modules.llm import service as llm
from app.modules.projects import service as projects
from app.modules.vkr_ai import inputs, queue, runner
from app.modules.vkr_ai.models import Job
from app.modules.vkr_ai.schemas import VkrAiJob, VkrAiRequest
from app.modules.vkr_supervision.links import activity_scope

type Enqueue = Callable[[UUID], Awaitable[None]]


def not_found() -> AppError:
    return AppError(ErrorCode.NOT_FOUND, "Задание ИИ не найдено", 404)


async def _view(session: AsyncSession, job: Job) -> VkrAiJob:
    view = VkrAiJob.model_validate(job, from_attributes=True)
    if job.status == "queued":
        view.queue_position = (await queue.positions(session, job.user_id)).get(job.id)
    return view


async def get(session: AsyncSession, pid: UUID, user: User, job_id: UUID) -> VkrAiJob:
    link_id = await activity_scope(session, pid, user)
    # Статус не должен смениться между чтением строки и вычислением позиции.
    job = await session.scalar(
        select(Job)
        .with_for_update(read=True)
        .where(
            Job.id == job_id, Job.project_id == pid, Job.user_id == user.id, Job.link_id == link_id
        )
    )
    if job is None:
        raise not_found()
    return await _view(session, job)


async def request(
    session: AsyncSession,
    pid: UUID,
    user: User,
    data: VkrAiRequest,
    settings: Settings,
    events: EventPublisher,
    enqueue: Enqueue,
) -> VkrAiJob:
    payload = await inputs.prepare(session, pid, user, data)
    revision = await asyncio.to_thread(inputs.digest, payload)
    # Два одновременных POST видят одну строку даже до отправки задания брокеру.
    # Удаление аккаунта тоже сначала блокирует его проекты, затем пользователя.
    await projects.lock_snapshot_revision(session, pid)
    if not await auth.lock_user_quota_claim(session, user.id):
        raise not_found()
    link_id = await activity_scope(session, pid, user, lock=True)
    existing = await session.scalar(
        select(Job)
        .with_for_update(read=True)
        .where(
            Job.project_id == pid,
            Job.user_id == user.id,
            Job.link_id == link_id,
            Job.kind == data.kind,
            Job.revision == revision,
            Job.status != "failed",
        )
    )
    if existing is not None:
        return await _view(session, existing)
    if data.kind not in runner.HANDLERS:
        raise not_implemented()
    await llm.ensure_quota(session, user.id, settings)
    job = Job(
        project_id=pid,
        user_id=user.id,
        link_id=link_id,
        kind=data.kind,
        revision=revision,
        payload=payload,
    )
    session.add(job)
    await session.flush()
    view = await _view(session, job)
    await session.commit()
    try:
        async with asyncio.timeout(5):
            await enqueue(job.id)
    except (TimeoutError, SendTaskError) as exc:
        # При позднем ответе Redis воркер уже мог забрать задание.
        failed = await session.scalar(
            update(Job)
            .where(Job.id == job.id, Job.status == "queued")
            .values(status="failed", finished_at=func.now(), payload=None, error=runner.FAILED)
            .returning(Job.id)
        )
        await session.commit()
        if failed:
            await runner.notify(events, user.id)
            raise AppError(ErrorCode.INTERNAL, "Очередь ИИ сейчас недоступна.", 500) from exc
    await runner.notify(events, user.id)
    return view
