"""Хранение состояния сборки PDF сравнения."""

from uuid import UUID, uuid4

from sqlalchemy import func, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.vkr_submissions.comparison_schemas import VkrComparisonPdf
from app.modules.vkr_submissions.models import Comparison, ComparisonPdfJob

RENDER_VERSION = 1

_REASONS = {
    "queue_unavailable": "Очередь сборки PDF недоступна",
    "compiler_unavailable": "Компилятор сравнения недоступен",
    "compiler_rejected": "Компилятор отклонил входы сравнения",
    "missing_input": "Один из файлов отправки недоступен",
    "latexdiff": "Не удалось подготовить PDF сравнения",
    "xelatex": "Не удалось собрать PDF сравнения",
    "latexdiff_timeout": "Сравнение LaTeX не уложилось во время сборки",
    "xelatex_timeout": "XeLaTeX не уложился во время сборки",
    "worker_timeout": "Истекло время ожидания сборки PDF",
    "artifact_unavailable": "Файл PDF сравнения недоступен",
    "internal": "Во время сборки PDF произошёл сбой",
}


async def initial_attempt(session: AsyncSession, comparison: Comparison) -> UUID | None:
    if comparison.from_submission_id == comparison.to_submission_id:
        return None
    return await session.scalar(
        insert(ComparisonPdfJob)
        .values(
            comparison_id=comparison.id,
            render_version=RENDER_VERSION,
            attempt_id=uuid4(),
            status="queued",
        )
        .on_conflict_do_nothing(index_elements=["comparison_id"])
        .returning(ComparisonPdfJob.attempt_id)
    )


async def retry(session: AsyncSession, comparison_id: UUID, attempt_id: UUID) -> UUID | None:
    new_attempt = await session.scalar(
        update(ComparisonPdfJob)
        .where(
            ComparisonPdfJob.comparison_id == comparison_id,
            ComparisonPdfJob.attempt_id == attempt_id,
            ComparisonPdfJob.status.in_(("error", "timeout")),
        )
        .values(
            attempt_id=uuid4(),
            render_version=RENDER_VERSION,
            status="queued",
            started_at=None,
            reason=None,
            compiler_version=None,
            updated_at=func.now(),
        )
        .returning(ComparisonPdfJob.attempt_id)
    )
    await session.commit()
    return new_attempt


async def get(session: AsyncSession, comparison_id: UUID) -> ComparisonPdfJob | None:
    return await session.get(ComparisonPdfJob, comparison_id, populate_existing=True)


def describe(comparison: Comparison, job: ComparisonPdfJob | None) -> VkrComparisonPdf:
    if job is None:
        same = comparison.from_submission_id == comparison.to_submission_id
        return VkrComparisonPdf(
            status="not_needed" if same else "error",
            attempt_id=None,
            download_url=None,
            reason=None if same else "artifact_unavailable",
            message=None if same else _REASONS["artifact_unavailable"],
        )
    link = f"/api/v1/projects/{comparison.project_id}/vkr/comparisons/{comparison.id}/pdf"
    return VkrComparisonPdf(
        status=job.status,
        attempt_id=job.attempt_id,
        download_url=link if job.status == "ready" else None,
        reason=job.reason,
        message=_REASONS.get(job.reason) if job.reason is not None else None,
    )


async def missing_artifact(session: AsyncSession, attempt_id: UUID) -> None:
    await session.execute(
        update(ComparisonPdfJob)
        .where(ComparisonPdfJob.attempt_id == attempt_id, ComparisonPdfJob.status == "ready")
        .values(status="error", reason="artifact_unavailable", pdf_sha256=None)
    )
    await session.commit()
