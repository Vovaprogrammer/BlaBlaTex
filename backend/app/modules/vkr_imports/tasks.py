"""Taskiq: забрать документ, перенести его через изолированный Pandoc и сохранить черновик."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import structlog
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.blob_locks import put_held
from app.core.broker import WorkerSessions, WorkerStorage, broker
from app.core.config import get_settings
from app.core.storage import Storage
from app.modules.vkr_imports.converter import ConversionError, ConvertedDocx, convert
from app.modules.vkr_imports.document import Rendered, render
from app.modules.vkr_imports.models import VkrImport, VkrImportImage
from app.modules.vkr_imports.service import RECOVERY_DELAY, Enqueue, wake

logger = structlog.get_logger(__name__)
LEASE = timedelta(seconds=120)
MAX_ATTEMPTS = 3
CONVERTER_SLOT = asyncio.Semaphore(1)
Convert = Callable[[bytes, Path], Awaitable[ConvertedDocx]]


@dataclass(frozen=True)
class Claim:
    import_id: UUID
    lease_id: UUID
    sha256: str


async def claim(session: AsyncSession, import_id: UUID) -> Claim | None:
    now = datetime.now(UTC)
    row = await session.scalar(
        select(VkrImport)
        .where(
            VkrImport.id == import_id,
            VkrImport.status.in_(("queued", "running")),
            VkrImport.expires_at > now,
        )
        .with_for_update()
    )
    if row is None or row.input_sha256 is None:
        return None
    if row.status == "running" and row.available_at is not None and row.available_at > now:
        return None
    if row.attempts >= MAX_ATTEMPTS:
        row.status = "failed"
        row.input_sha256 = None
        row.available_at = None
        row.lease_id = None
        row.error = "Обработка документа прервана. Загрузите его снова."
        await session.commit()
        return None
    row.status = "running"
    row.lease_id = uuid4()
    row.available_at = now + LEASE
    row.attempts += 1
    result = Claim(row.id, row.lease_id, row.input_sha256)
    await session.commit()
    return result


async def finish(
    session: AsyncSession,
    storage: Storage,
    claimed: Claim,
    result: Rendered | None,
    error: ConversionError | None,
) -> None:
    row = await session.scalar(
        select(VkrImport)
        .where(
            VkrImport.id == claimed.import_id,
            VkrImport.status == "running",
            VkrImport.lease_id == claimed.lease_id,
            VkrImport.expires_at > datetime.now(UTC),
        )
        .with_for_update()
    )
    if row is None:
        return
    row.lease_id = None
    row.available_at = None
    if result is not None:
        for image in result.images:
            data = await asyncio.to_thread(image.bytes)
            session.add(
                VkrImportImage(
                    import_id=row.id,
                    name=image.name,
                    sha256=await put_held(session, storage, data),
                    mime=image.mime,
                    size=len(data),
                )
            )
        row.document = result.document.model_dump(mode="json")
        row.report = result.report.model_dump(mode="json")
        row.status = "ready"
    elif error is not None and error.retryable and row.attempts < MAX_ATTEMPTS:
        row.status = "queued"
        row.available_at = datetime.now(UTC) + RECOVERY_DELAY
        await session.commit()
        return
    else:
        row.status = "failed"
        row.error = str(error) if error else "Документ Word не удалось перенести."
    row.input_sha256 = None
    await session.commit()


async def run(
    import_id: UUID,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: Storage,
    socket_path: Path,
    convert_docx: Convert = convert,
) -> None:
    async with CONVERTER_SLOT:
        async with sessionmaker() as session:
            claimed = await claim(session, import_id)
        if claimed is None:
            return

        result = None
        error = None
        try:
            data = await storage.get(claimed.sha256)
            converted = await convert_docx(data, socket_path)
            result = await asyncio.to_thread(render, converted)
            if not result.document.chapters:
                raise ConversionError("В документе Word нет текста для переноса.")
            for image in result.images:
                # Проверяем весь результат до начала транзакции.
                await asyncio.to_thread(image.bytes)
        except ConversionError as failure:
            error, result = failure, None
        except (OSError, ValueError, RecursionError):
            error, result = ConversionError("Документ Word не удалось перенести."), None
        async with sessionmaker() as session:
            await finish(session, storage, claimed, result, error)


@broker.task(task_name="vkr.import_docx")
async def run_docx_import(
    import_id: UUID, sessionmaker: WorkerSessions, storage: WorkerStorage
) -> None:
    await run(import_id, sessionmaker, storage, get_settings().docx_converter_socket)


async def enqueue_import(import_id: UUID) -> None:
    await run_docx_import.kiq(import_id)


async def sweep(sessionmaker: async_sessionmaker[AsyncSession], enqueue: Enqueue) -> None:
    now = datetime.now(UTC)
    async with sessionmaker() as session:
        expired = select(VkrImport.id).where(VkrImport.expires_at <= now).limit(100)
        await session.execute(delete(VkrImport).where(VkrImport.id.in_(expired)))
        candidates = await session.scalars(
            select(VkrImport)
            .where(
                VkrImport.status.in_(("queued", "running")),
                VkrImport.available_at <= now,
                VkrImport.expires_at > now,
            )
            .order_by(VkrImport.available_at)
            .limit(30)
            .with_for_update(skip_locked=True)
        )
        queued: list[UUID] = []
        for candidate in candidates:
            # Инвалидируем просроченный захват до повторной постановки.
            candidate.status = "queued"
            candidate.lease_id = None
            candidate.available_at = now + RECOVERY_DELAY
            queued.append(candidate.id)
        await session.commit()
    for import_id in queued:
        await wake(enqueue, import_id)


async def watch_imports(sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    while True:
        try:
            await sweep(sessionmaker, enqueue_import)
        except Exception as error:
            logger.warning("vkr_import_sweep_failed", error_type=type(error).__name__)
        await asyncio.sleep(RECOVERY_DELAY.total_seconds())
