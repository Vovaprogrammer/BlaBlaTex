"""Подписанные сканы ВКР и их ссылки в хранилище."""

import asyncio
import hashlib
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import PurePosixPath

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import blob_locks
from app.core.errors import AppError, ErrorCode, request_error
from app.core.storage import BlobNotFoundError, Storage
from app.modules.blobs import service as blobs_service
from app.modules.projects import filetypes, service
from app.modules.projects.models import Project, VkrScan
from app.modules.projects.paths import InvalidPathError, validate_path
from app.modules.projects.vkr_schemas import ScanMime, ScanSlot
from app.modules.vkr_proposals import references as proposal_references
from app.modules.vkr_submissions import references as submission_references

_SCAN_TYPES: dict[str, ScanMime] = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}


@dataclass(frozen=True)
class ScanSource:
    slot: ScanSlot
    mime: ScanMime
    content: bytes


def scan_too_large() -> AppError:
    limit = service.UPLOAD_FILE_MAX_BYTES // service.MB
    return AppError(ErrorCode.PAYLOAD_TOO_LARGE, f"Скан не может быть больше {limit} МБ", 413)


def _check_scan(upload: service.IncomingFile) -> tuple[str, ScanMime, str]:
    try:
        filename = validate_path(upload.name)
    except InvalidPathError as error:
        raise request_error(["body", "file"], str(error)) from None
    if "/" in filename:
        raise request_error(["body", "file"], "Имя скана должно быть без папок")
    mime = _SCAN_TYPES.get(PurePosixPath(filename).suffix.lower())
    if mime is None:
        raise filetypes.unsupported(filename, "Загрузите скан в формате PDF, PNG или JPEG")
    if upload.size == 0:
        raise request_error(["body", "file"], "Выбранный скан пустой")
    if upload.size > service.UPLOAD_FILE_MAX_BYTES:
        raise scan_too_large()
    filetypes.check_binary(filename, upload.file)
    upload.file.seek(0)
    # Хеш известен ещё до записи. Если запись или commit оборвутся, можно убрать blob
    # обычной проверкой ссылок, в том числе если put_held не успел вернуть хеш.
    digest = hashlib.file_digest(upload.file, "sha256").hexdigest()
    upload.file.seek(0)
    return filename, mime, digest


def _scan_not_found() -> AppError:
    return AppError(ErrorCode.NOT_FOUND, "Подписанный скан не найден", 404)


async def list_scans(session: AsyncSession, project: Project) -> Sequence[VkrScan]:
    service.require_vkr(project)
    statement = select(VkrScan).where(VkrScan.project_id == project.id).order_by(VkrScan.slot)
    return (await session.scalars(statement)).all()


async def open_scan(
    session: AsyncSession, storage: Storage, project: Project, slot: ScanSlot
) -> tuple[VkrScan, AsyncIterator[bytes]]:
    service.require_vkr(project)
    # Замена и удаление строки ждут, пока скачивание откроет blob, на который она ссылается.
    # Сессия запроса освобождает блокировку до передачи ответа клиенту.
    scan = await session.get(VkrScan, (project.id, slot), with_for_update={"read": True})
    if scan is None:
        raise _scan_not_found()
    try:
        stream = await storage.open_stream(scan.blob_sha256)
    except BlobNotFoundError:
        raise _scan_not_found() from None
    return scan, stream


async def read_build_scans(
    session: AsyncSession, storage: Storage, project: Project
) -> list[ScanSource]:
    """Снимок позиций и их содержимого на начало электронной сборки."""
    service.require_vkr(project)
    statement = (
        select(VkrScan)
        .where(VkrScan.project_id == project.id)
        .order_by(VkrScan.slot)
        .with_for_update(read=True)
    )
    result = []
    for scan in await session.scalars(statement):
        # Замена и удаление скана ждут, пока воркер прочитает выбранный файл.
        try:
            content = await storage.get(scan.blob_sha256)
        except BlobNotFoundError:
            raise _scan_not_found() from None
        result.append(ScanSource(scan.slot, scan.mime, content))
    return result


async def save_scan(
    session: AsyncSession,
    storage: Storage,
    project: Project,
    slot: ScanSlot,
    upload: service.IncomingFile,
) -> VkrScan:
    service.require_vkr(project)
    filename, mime, digest = await asyncio.to_thread(_check_scan, upload)
    attempted_write = False
    previous_sha = None
    try:
        # Та же блокировка, что у загрузки обычных файлов, прогонов и удаления проекта.
        await service.lock_project_for_metadata(session, project)
        scan = await session.get(VkrScan, (project.id, slot))
        await service.ensure_project_capacity(
            session, project.id, upload.size - (scan.size if scan else 0)
        )
        attempted_write = True
        sha = await blob_locks.put_held(session, storage, upload.file)
        if scan is None:
            scan = VkrScan(
                project_id=project.id,
                slot=slot,
                filename=filename,
                mime=mime,
                size=upload.size,
                blob_sha256=sha,
            )
            session.add(scan)
        else:
            previous_sha = scan.blob_sha256
            scan.filename = filename
            scan.mime = mime
            scan.size = upload.size
            scan.blob_sha256 = sha
        project.updated_at = datetime.now(UTC)
        await session.commit()
    except Exception:
        await session.rollback()
        if attempted_write:
            await blobs_service.delete_unreferenced(session, storage, {digest})
        raise
    if previous_sha is not None and previous_sha != sha:
        await blobs_service.delete_unreferenced(session, storage, {previous_sha})
    return scan


async def delete_scan(
    session: AsyncSession, storage: Storage, project: Project, slot: ScanSlot
) -> None:
    service.require_vkr(project)
    await service.lock_project_for_metadata(session, project)
    scan = await session.get(VkrScan, (project.id, slot))
    sha = None if scan is None else scan.blob_sha256
    if scan is not None:
        await session.delete(scan)
        project.updated_at = datetime.now(UTC)
    await session.commit()
    if sha is not None:
        await blobs_service.delete_unreferenced(session, storage, {sha})


async def delete_project(session: AsyncSession, storage: Storage, project: Project) -> None:
    await service.lock_snapshot_revision(session, project.id)
    sha256s = await proposal_references.project_blobs(session, [project.id])
    sha256s |= await submission_references.project_blobs(session, [project.id])
    sha256s |= await service.delete_project(session, project)
    if sha256s:
        await blobs_service.delete_unreferenced(session, storage, sha256s)
