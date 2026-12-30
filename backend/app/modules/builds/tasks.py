"""Сборки в воркере (architecture.md 2, 9.1): задача сборки, постановка в очередь и
фоновая проверка зависших и потерянных сборок."""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from time import monotonic
from typing import Annotated

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from taskiq import TaskiqDepends, TaskiqState
from taskiq.exceptions import SendTaskError

from app.core.broker import WorkerEvents, WorkerSessions, WorkerStorage, broker, get_resource
from app.core.errors import AppError, ErrorCode
from app.core.events import BuildDocument, EventPublisher
from app.modules.builds import service
from app.modules.builds.compiler import CompilerClient
from app.modules.builds.models import Build
from app.modules.projects.models import Project

logger = structlog.get_logger(__name__)

# Как часто воркер ищет зависшие и потерянные сборки (service.STALE_AFTER, LOST_AFTER).
SWEEP_INTERVAL_S = 30
# Сколько POST /builds ждёт очередь. Без срока при недоступном Redis запрос висел бы
# десятки секунд: клиент redis повторяет подключение с паузами.
ENQUEUE_TIMEOUT_S = 5

# Как разбудить воркер для сборки: в API и воркере — задача ниже, в тестах — подмена.
Enqueue = Callable[[uuid.UUID], Awaitable[None]]


def get_compiler(state: Annotated[TaskiqState, TaskiqDepends()]) -> CompilerClient:
    """Клиент компилятора воркера."""
    compiler: CompilerClient = get_resource(state, "compiler")
    return compiler


WorkerCompiler = Annotated[CompilerClient, TaskiqDepends(get_compiler)]


@broker.task(task_name="builds.run")
async def run_build(
    build_id: uuid.UUID,
    sessionmaker: WorkerSessions,
    storage: WorkerStorage,
    compiler: WorkerCompiler,
    events: WorkerEvents,
) -> None:
    """Собирает сборку из очереди, а за ней — ожидающие сборки её проекта.

    Задание может прийти повторно — тогда сборка уже начата, и задача ничего не делает.
    """
    await service.run_project_builds(sessionmaker, storage, compiler, events, build_id)


async def enqueue_build(build_id: uuid.UUID) -> None:
    """Отправляет сборку воркеру. Очередь недоступна — SendTaskError."""
    await run_build.kiq(build_id)


async def request_build(
    session: AsyncSession,
    project: Project,
    enqueue: Enqueue = enqueue_build,
    *,
    document: BuildDocument = "main",
) -> Build:
    """Ставит сборку в очередь и будит воркер — для POST /builds и compile() у агента (B2.5).

    Пока сборка выбранного документа ждёт в очереди, возвращается она же, и воркер второй раз не
    будится. Очередь недоступна — 500, а новая сборка удаляется: без воркера она так и
    ждала бы в очереди.
    """
    build, created = await service.queue_build(session, project, document)
    if created:
        try:
            async with asyncio.timeout(ENQUEUE_TIMEOUT_S):
                await enqueue(build.id)
        except (SendTaskError, TimeoutError) as error:
            reason = repr(error.__cause__ or error)
            if await service.resolve_enqueue_failure(session, build.id):
                # Подтверждение опоздало. Возвращаем тот же ответ, что при быстрой доставке.
                logger.info("build_queue_slow", build_id=str(build.id), reason=reason)
                return build
            logger.warning("build_queue_unavailable", build_id=str(build.id), reason=reason)
            raise AppError(ErrorCode.INTERNAL, service.COMPILER_UNAVAILABLE_MESSAGE, 500) from error
    return build


async def sweep_builds(
    sessionmaker: async_sessionmaker[AsyncSession],
    events: EventPublisher,
    enqueue: Enqueue = enqueue_build,
) -> None:
    """Ставит timeout зависшим сборкам и снова отправляет воркеру потерянные."""
    async with sessionmaker() as session:
        await service.mark_stale_builds(session, events)
        lost = await service.lost_queued_builds(session)
        deadline = monotonic() + service.LOST_AFTER.total_seconds()
        await session.commit()

    async def retry(build_id: uuid.UUID) -> None:
        # Если commit задержался, другой воркер уже мог забрать эту запись.
        remaining = deadline - monotonic()
        if remaining <= 0:
            return
        try:
            async with asyncio.timeout(min(ENQUEUE_TIMEOUT_S, remaining)):
                await enqueue(build_id)
        except Exception as error:
            # Сбой одной отправки не должен отменять соседние задачи в TaskGroup.
            logger.warning(
                "build_requeue_failed", build_id=str(build_id), reason=type(error).__name__
            )
            return
        logger.info("build_requeued", build_id=str(build_id))

    # Один недоступный запрос не задерживает другие задания до следующего обхода.
    async with asyncio.TaskGroup() as group:
        for build_id in lost:
            group.create_task(retry(build_id))


async def watch_builds(
    sessionmaker: async_sessionmaker[AsyncSession],
    events: EventPublisher,
    interval_s: float = SWEEP_INTERVAL_S,
) -> None:
    """Проверяет сборки сразу и потом каждые interval_s секунд, пока работает воркер.

    Так воркер, поднявшийся после падения, сам подбирает то, что осталось от прежнего.
    Сбой одной проверки (недоступны база или Redis) не останавливает следующие.
    """
    while True:
        try:
            await sweep_builds(sessionmaker, events)
        except Exception:
            logger.exception("build_sweep_failed")
        await asyncio.sleep(interval_s)
