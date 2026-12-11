"""Очередь и сборка PDF сравнения из неизменяемых снимков."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from uuid import UUID

import structlog
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from taskiq.exceptions import SendTaskError

from app.core import blob_locks
from app.core.broker import WorkerSessions, WorkerStorage, broker
from app.core.storage import BlobNotFoundError, Storage
from app.modules.builds.compiler import (
    CompilerClient,
    CompilerError,
    CompileResult,
    CompilerRejectedError,
)
from app.modules.builds.service import MAX_PDF_BYTES, build_input, pack_input_archive
from app.modules.builds.tasks import ENQUEUE_TIMEOUT_S, SWEEP_INTERVAL_S, WorkerCompiler
from app.modules.vkr_proposals.snapshot import SnapshotFile
from app.modules.vkr_submissions import service
from app.modules.vkr_submissions.comparison_schemas import PdfStatus
from app.modules.vkr_submissions.models import Comparison, ComparisonPdfJob, Submission
from app.modules.vkr_submissions.pdf_state import RENDER_VERSION
from app.modules.vkr_submissions.snapshot_files import thesis_files

_RENDER_DEADLINE_S = 240
_STALE_AFTER = timedelta(seconds=_RENDER_DEADLINE_S + 30)
_DELIVERY_LEASE = timedelta(minutes=5)
EnqueuePdf = Callable[[UUID], Awaitable[None]]

logger = structlog.get_logger(__name__)


async def _inputs(session: AsyncSession, submission: Submission) -> tuple[str, list[SnapshotFile]]:
    main = submission.snapshot.get("main")
    if not isinstance(main, str):
        raise BlobNotFoundError("Нет точки входа записки")
    files = await thesis_files(session, submission.id)
    if main not in files:
        raise BlobNotFoundError("Нет точки входа записки")
    return main, list(files.values())


async def _render(
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: Storage,
    compiler: CompilerClient,
    comparison_id: UUID,
) -> tuple[CompileResult, str]:
    async with sessionmaker() as session:
        pair = (
            await session.execute(
                select(
                    Comparison.project_id,
                    Comparison.from_submission_id,
                    Comparison.to_submission_id,
                ).where(Comparison.id == comparison_id)
            )
        ).one_or_none()
        if pair is None:
            raise BlobNotFoundError("Отправки удалены")
        project_id, from_id, to_id = pair
        before = await service.find_submission(session, project_id, from_id)
        after = await service.find_submission(session, project_id, to_id)
        from_main, old_files = await _inputs(session, before)
        to_main, new_files = await _inputs(session, after)
    version = await compiler.version()
    before_inputs = await asyncio.to_thread(
        lambda: [build_input(file.build_file()) for file in old_files]
    )
    from_archive = await pack_input_archive(storage, before_inputs)
    after_inputs = await asyncio.to_thread(
        lambda: [build_input(file.build_file()) for file in new_files]
    )
    to_archive = await pack_input_archive(storage, after_inputs)
    result = await compiler.compile_diff(
        from_archive, to_archive, from_main=from_main, to_main=to_main
    )
    return result, version


async def _finish(
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: Storage,
    attempt_id: UUID,
    status: PdfStatus,
    reason: str | None,
    *,
    pdf: bytes | None = None,
    compiler_version: str | None = None,
) -> None:
    async with sessionmaker() as session:
        job = await session.scalar(
            select(ComparisonPdfJob)
            .where(ComparisonPdfJob.attempt_id == attempt_id, ComparisonPdfJob.status == "running")
            .with_for_update()
        )
        if job is None:
            return
        if pdf is not None:
            try:
                job.pdf_sha256 = await blob_locks.put_held(session, storage, pdf)
            except OSError:
                status, reason = "error", "artifact_unavailable"
        job.status = status
        job.reason = reason
        job.compiler_version = compiler_version
        await session.commit()


async def run_pdf(
    attempt_id: UUID,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: Storage,
    compiler: CompilerClient,
) -> None:
    # Архивы собираются только для попыток, допущенных к компилятору.
    async with compiler.diff_preparation:
        await _run_attempt(attempt_id, sessionmaker, storage, compiler)


async def _run_attempt(
    attempt_id: UUID,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: Storage,
    compiler: CompilerClient,
) -> None:
    async with sessionmaker() as session:
        comparison_id = await session.scalar(
            update(ComparisonPdfJob)
            .where(
                ComparisonPdfJob.attempt_id == attempt_id,
                ComparisonPdfJob.status == "queued",
            )
            .values(status="running", started_at=func.now(), render_version=RENDER_VERSION)
            .returning(ComparisonPdfJob.comparison_id)
        )
        await session.commit()
    if comparison_id is None:
        return

    version = None
    pdf = None
    status: PdfStatus = "error"
    try:
        async with asyncio.timeout(_RENDER_DEADLINE_S):
            result, version = await _render(sessionmaker, storage, compiler, comparison_id)
        stage = result.stage or "xelatex"
        if result.status == "timeout":
            status, reason = "timeout", f"{stage}_timeout"
        elif result.status == "error":
            reason = stage
        elif result.pdf and len(result.pdf) <= MAX_PDF_BYTES and result.pdf.startswith(b"%PDF-"):
            status, reason, pdf = "ready", None, result.pdf
        else:
            reason = "artifact_unavailable"
    except TimeoutError:
        status, reason = "timeout", "worker_timeout"
    except BlobNotFoundError:
        reason = "missing_input"
    except CompilerRejectedError:
        reason = "compiler_rejected"
    except CompilerError:
        reason = "compiler_unavailable"
    except Exception as error:
        logger.error(
            "vkr_diff_pdf_failed", attempt_id=str(attempt_id), error_type=type(error).__name__
        )
        reason = "internal"
    await _finish(
        sessionmaker, storage, attempt_id, status, reason, pdf=pdf, compiler_version=version
    )


@broker.task(task_name="vkr_submissions.build_diff_pdf")
async def build_diff_pdf(
    attempt_id: UUID,
    sessionmaker: WorkerSessions,
    storage: WorkerStorage,
    compiler: WorkerCompiler,
) -> None:
    await run_pdf(attempt_id, sessionmaker, storage, compiler)


async def enqueue_pdf(attempt_id: UUID) -> None:
    await build_diff_pdf.kiq(attempt_id)


async def dispatch_pdf(session: AsyncSession, attempt_id: UUID | None, enqueue: EnqueuePdf) -> None:
    if attempt_id is None:
        return
    try:
        async with asyncio.timeout(ENQUEUE_TIMEOUT_S):
            await enqueue(attempt_id)
    except (SendTaskError, TimeoutError):
        await session.execute(
            update(ComparisonPdfJob)
            .where(ComparisonPdfJob.attempt_id == attempt_id, ComparisonPdfJob.status == "queued")
            .values(status="error", reason="queue_unavailable")
        )
    else:
        await session.execute(
            update(ComparisonPdfJob)
            .where(ComparisonPdfJob.attempt_id == attempt_id, ComparisonPdfJob.status == "queued")
            .values(updated_at=func.now())
        )
    await session.commit()


async def claim_expired_deliveries(session: AsyncSession) -> list[UUID]:
    waiting = (
        select(ComparisonPdfJob.attempt_id)
        .where(
            ComparisonPdfJob.status == "queued",
            ComparisonPdfJob.updated_at < func.now() - _DELIVERY_LEASE,
        )
        .order_by(ComparisonPdfJob.updated_at)
        .limit(100)
        .with_for_update(skip_locked=True)
    )
    return list(
        await session.scalars(
            update(ComparisonPdfJob)
            .where(ComparisonPdfJob.attempt_id.in_(waiting))
            .values(updated_at=func.now())
            .returning(ComparisonPdfJob.attempt_id)
        )
    )


async def watch_pdf_jobs(sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    while True:
        try:
            async with sessionmaker() as session:
                await session.execute(
                    update(ComparisonPdfJob)
                    .where(
                        ComparisonPdfJob.status == "running",
                        ComparisonPdfJob.started_at < func.now() - _STALE_AFTER,
                    )
                    .values(status="timeout", reason="worker_timeout")
                )
                attempts = await claim_expired_deliveries(session)
                await session.commit()
            for attempt_id in attempts:
                async with asyncio.timeout(ENQUEUE_TIMEOUT_S):
                    await enqueue_pdf(attempt_id)
        except Exception as error:
            logger.warning("vkr_diff_pdf_sweep_failed", error_type=type(error).__name__)
        await asyncio.sleep(SWEEP_INTERVAL_S)
