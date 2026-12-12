"""Выполнение задания по сохранённому входу без доступа к рабочему проекту."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID

import structlog
from pydantic import JsonValue, SecretStr
from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import undefer

from app.core.config import Settings
from app.core.errors import AppError
from app.core.events import EventPublisher, EventType, VkrActivityUpdatedData
from app.modules.agent.contract import RunResult
from app.modules.auth import service as auth
from app.modules.llm import service as llm
from app.modules.vkr_ai import queue
from app.modules.vkr_ai.models import Job, Kind

logger = structlog.get_logger(__name__)
TIMEOUT_S = 20 * 60
STATE_POLL_S = 1.0
FAILED = "Не удалось выполнить запрос. Попробуйте ещё раз."
INTERRUPTED = "Запрос прерван. Запустите его ещё раз."
type Sessions = async_sessionmaker[AsyncSession]


@dataclass(frozen=True)
class Request:
    job_id: UUID
    kind: Kind
    payload: dict[str, JsonValue] = field(repr=False)
    max_tokens: int
    user_key: SecretStr | None = field(repr=False)


type Handler = Callable[[Request], Awaitable[RunResult]]
# Обработчики сводок и проверки содержания подключаются в A5.3 и A5.4.
HANDLERS: dict[Kind, Handler] = {}


async def notify(events: EventPublisher, user_id: UUID) -> None:
    await events.publish(user_id, EventType.VKR_AI_UPDATED, VkrActivityUpdatedData())


async def _claim(session: AsyncSession, job_id: UUID) -> Job | None:
    waiting = select(Job).where(Job.id == job_id, Job.status == "queued")
    user_id = await session.scalar(waiting.with_only_columns(Job.user_id))
    if user_id is None or not await queue.can_start(session, user_id, job_id):
        return None
    job = await session.scalar(waiting.options(undefer(Job.payload)).with_for_update())
    if job is not None:
        job.status = "running"
        job.started_at = datetime.now(UTC)
        queue.reserve(session, user_id, job.id, job.started_at + timedelta(seconds=TIMEOUT_S + 30))
        await session.commit()
    return job


async def execute(
    job_id: UUID, sessions: Sessions, events: EventPublisher, settings: Settings
) -> UUID | None:
    async with sessions() as session:
        job = await _claim(session, job_id)
    if job is None:
        return None
    await notify(events, job.user_id)
    error = None
    result = None
    key = None
    try:
        async with asyncio.timeout(TIMEOUT_S):
            async with sessions() as session:
                key = await llm.key_for_run(session, job.user_id, settings)
                active = await _is_running(session, job.id)
            if active:
                assert job.payload is not None
                request = Request(
                    job.id,
                    job.kind,
                    job.payload,
                    settings.vkr_ai_max_tokens or settings.agent_run_max_tokens,
                    key,
                )
                result = await _execute_handler(sessions, request)
            if result is None:
                error = INTERRUPTED
            elif result.status != "done":
                error = result.error or FAILED
    except AppError as exc:
        error = exc.message
    except TimeoutError:
        error = INTERRUPTED
    except asyncio.CancelledError:
        await asyncio.shield(_finish(sessions, events, job, None, INTERRUPTED, False))
        raise
    except Exception as exc:
        logger.warning("vkr_ai_failed", job_id=str(job.id), error_type=type(exc).__name__)
        error = FAILED
    await asyncio.shield(_finish(sessions, events, job, result, error, key is None))
    return job.user_id


async def _is_running(session: AsyncSession, job_id: UUID) -> bool:
    status = await session.scalar(select(Job.status).where(Job.id == job_id))
    return status == "running"


async def _execute_handler(sessions: Sessions, request: Request) -> RunResult | None:
    async def compute() -> RunResult:
        return await HANDLERS[request.kind](request)

    handler = asyncio.create_task(compute())
    try:
        while not handler.done():
            done, _ = await asyncio.wait((handler,), timeout=STATE_POLL_S)
            if done:
                break
            try:
                async with sessions() as session:
                    running = await _is_running(session, request.job_id)
            except SQLAlchemyError as error:
                logger.warning("vkr_ai_state_failed", error_type=type(error).__name__)
                continue
            if not running:
                # Отвязка или удаление работы удаляет строку. Место в очереди
                # освобождается только после остановки обработчика и записи расхода.
                handler.cancel()
                (result,) = await asyncio.gather(handler, return_exceptions=True)
                return result if isinstance(result, RunResult) else None
        return handler.result()
    finally:
        if not handler.done():
            handler.cancel()
            await asyncio.gather(handler, return_exceptions=True)


async def _finish(
    sessions: Sessions,
    events: EventPublisher,
    job: Job,
    result: RunResult | None,
    error: str | None,
    metered: bool,
) -> None:
    async with sessions() as session:
        if not await auth.lock_user_reference(session, job.user_id):
            return
        if result is not None and metered:
            usage = result.usage
            await llm.record_usage(
                session, job.user_id, job.id, usage.tokens_in, usage.tokens_out, usage.cost
            )
        await session.execute(
            update(Job)
            .where(Job.id == job.id, Job.status == "running")
            .values(
                status="failed" if error else "done",
                error=error,
                finished_at=func.now(),
                result=result.text if result and not error else None,
                payload=None,
            )
        )
        await queue.release(session, job.user_id, job.id)
        await session.commit()
    await notify(events, job.user_id)


async def sweep(
    sessions: Sessions, events: EventPublisher, enqueue: Callable[[UUID], Awaitable[None]]
) -> None:
    async with sessions() as session:
        expired = (
            await session.scalars(
                update(Job)
                .where(
                    Job.status == "running",
                    Job.started_at < func.now() - timedelta(seconds=TIMEOUT_S + 30),
                )
                .values(status="failed", finished_at=func.now(), error=INTERRUPTED, payload=None)
                .returning(Job.user_id)
            )
        ).all()
        await queue.release_expired(session)
        due = (
            select(Job.id)
            .where(Job.status == "queued", Job.last_enqueued_at < func.now() - timedelta(minutes=2))
            .order_by(Job.last_enqueued_at)
            .limit(32)
            .with_for_update(skip_locked=True)
        )
        lost = (
            await session.scalars(
                update(Job)
                .where(Job.id.in_(due))
                .values(last_enqueued_at=func.now())
                .returning(Job.id)
            )
        ).all()
        await session.commit()
    for user_id in expired:
        await notify(events, user_id)
    for job_id in lost:
        await enqueue(job_id)
