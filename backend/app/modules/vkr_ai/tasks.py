"""Доставка и восстановление заданий общей очереди ВКР."""

import asyncio
from uuid import UUID

import structlog

from app.core.broker import WorkerEvents, WorkerSessions, broker
from app.core.config import get_settings
from app.core.events import ACTIVITY_PREFIX, EventBus
from app.modules.vkr_ai import queue, runner

logger = structlog.get_logger(__name__)


@broker.task(task_name="vkr.ai")
async def run_job(job_id: UUID, sessions: WorkerSessions, events: WorkerEvents) -> None:
    personal = EventBus(events.redis, prefix=ACTIVITY_PREFIX)
    user_id = await runner.execute(job_id, sessions, personal, get_settings())
    if user_id is not None:
        await wake_next(sessions, user_id)


async def enqueue(job_id: UUID) -> None:
    await run_job.kiq(job_id)


async def wake_next(sessions: runner.Sessions, user_id: UUID) -> None:
    # Более ранняя доставка следующей задачи могла застать пользователя занятым.
    from app.modules.vkr_proposals.tasks import enqueue_proposal

    async with sessions() as session:
        jobs = await queue.pending(session, user_id)
    if jobs and not any(job.running for job in jobs):
        send = enqueue_proposal if jobs[0].proposal else enqueue
        await send(jobs[0].id)


async def watch_jobs(sessions: runner.Sessions, events: EventBus) -> None:
    personal = EventBus(events.redis, prefix=ACTIVITY_PREFIX)
    while True:
        try:
            await runner.sweep(sessions, personal, enqueue)
        except Exception as exc:
            logger.warning("vkr_ai_sweep_failed", error_type=type(exc).__name__)
        await asyncio.sleep(30)
