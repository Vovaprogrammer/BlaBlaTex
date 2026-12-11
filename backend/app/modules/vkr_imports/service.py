"""Хранилище и жизненный цикл импорта. Работа с DOCX выполняется вне API."""

import asyncio
import hashlib
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

import structlog
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.core.blob_locks import put_held
from app.core.errors import AppError, ErrorCode
from app.core.storage import Storage
from app.modules.projects import service as projects
from app.modules.projects.models import Project
from app.modules.vkr_imports.converter import validate_docx
from app.modules.vkr_imports.models import VkrImport
from app.modules.vkr_imports.schemas import VkrImportDetail, VkrImportInfo, VkrImportReport

logger = structlog.get_logger(__name__)
RETENTION = timedelta(hours=24)
RECOVERY_DELAY = timedelta(seconds=30)
Enqueue = Callable[[UUID], Awaitable[None]]


def conflict(message: str) -> AppError:
    return AppError(ErrorCode.FILE_CONFLICT, message, 409)


def _not_found() -> AppError:
    return AppError(ErrorCode.NOT_FOUND, "Импорт не найден или срок его хранения истёк.", 404)


def info(row: VkrImport) -> VkrImportInfo:
    return VkrImportInfo(import_id=row.id, status=row.status)


async def by_request(
    session: AsyncSession, project_id: UUID, request_id: UUID, digest: str
) -> VkrImport | None:
    """Вызывается под замком проекта. Два поста с одним ID создают только одну запись."""
    row = await session.scalar(
        select(VkrImport).where(
            VkrImport.project_id == project_id, VkrImport.request_id == request_id
        )
    )
    if row is not None and row.expires_at is not None and row.expires_at <= datetime.now(UTC):
        await session.delete(row)
        await session.flush()
        return None
    if row is not None and row.request_hash != digest:
        raise conflict("Этот идентификатор уже использован для другого импорта.")
    return row


async def submit_docx(
    session: AsyncSession,
    project: Project,
    request_id: UUID,
    data: bytes,
    filename: str,
    storage: Storage,
    enqueue: Enqueue,
) -> VkrImportInfo:
    projects.require_vkr(project)
    await asyncio.to_thread(validate_docx, data, filename)
    digest = hashlib.sha256(b"docx\0" + data).hexdigest()
    project_id = project.id
    await projects.lock_snapshot_revision(session, project_id)
    row = await by_request(session, project_id, request_id, digest)
    if row is None:
        now = datetime.now(UTC)
        row = VkrImport(
            project_id=project_id,
            request_id=request_id,
            request_hash=digest,
            input_sha256=await put_held(session, storage, data),
            status="queued",
            expires_at=now + RETENTION,
            available_at=now + RECOVERY_DELAY,
        )
        session.add(row)
        await session.flush()
    result = info(row)
    await session.commit()
    if result.status == "queued":
        await wake(enqueue, result.import_id)
    return result


async def wake(enqueue: Enqueue, import_id: UUID) -> None:
    try:
        await enqueue(import_id)
    except Exception as error:
        # Загрузка уже сохранена. Фоновая проверка повторно поставит её в очередь.
        logger.warning("vkr_import_enqueue_failed", error_type=type(error).__name__)


async def get_row(
    session: AsyncSession,
    project: Project,
    import_id: UUID,
    *,
    lock: bool = False,
    draft: bool = False,
) -> VkrImport:
    projects.require_vkr(project)
    statement = select(VkrImport).where(
        VkrImport.id == import_id,
        VkrImport.project_id == project.id,
        or_(VkrImport.expires_at.is_(None), VkrImport.expires_at > datetime.now(UTC)),
    )
    if lock:
        statement = statement.with_for_update()
    if draft:
        statement = statement.options(undefer(VkrImport.document), undefer(VkrImport.preview))
    row = await session.scalar(statement)
    if row is None:
        raise _not_found()
    return row


async def get_detail(session: AsyncSession, project: Project, import_id: UUID) -> VkrImportDetail:
    row = await get_row(session, project, import_id)
    return VkrImportDetail(
        import_id=row.id,
        status=row.status,
        report=VkrImportReport.model_validate(row.report) if row.report is not None else None,
        error=row.error,
    )
