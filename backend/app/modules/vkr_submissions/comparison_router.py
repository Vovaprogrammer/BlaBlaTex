"""HTTP-интерфейс сравнения отправок ВКР."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from fastapi.responses import StreamingResponse

from app.core.db import DbSession
from app.core.errors import AppError, ErrorCode, ErrorResponse
from app.core.http import content_disposition
from app.core.storage import BlobNotFoundError, StorageDep
from app.modules.auth.dependencies import BrowserUser
from app.modules.vkr_submissions import comparison, pdf_state
from app.modules.vkr_submissions.comparison_schemas import (
    VkrComparison,
    VkrComparisonRequest,
    VkrComparisonRetry,
    VkrComparisonSide,
)
from app.modules.vkr_submissions.models import Comparison
from app.modules.vkr_submissions.tasks import EnqueuePdf, dispatch_pdf, enqueue_pdf

router = APIRouter(prefix="/projects/{pid}/vkr/comparisons", tags=["vkr"])


def get_pdf_enqueue() -> EnqueuePdf:
    return enqueue_pdf


PdfEnqueue = Annotated[EnqueuePdf, Depends(get_pdf_enqueue)]


async def _response(session: DbSession, saved: Comparison) -> VkrComparison:
    job = await pdf_state.get(session, saved.id)
    return comparison.output(saved, pdf_state.describe(saved, job))


@router.post(
    "",
    responses={409: {"model": ErrorResponse, "description": "Нет пары по умолчанию"}},
)
async def compare_vkr_submissions(
    pid: UUID,
    data: VkrComparisonRequest,
    user: BrowserUser,
    session: DbSession,
    response: Response,
    enqueue: PdfEnqueue,
) -> VkrComparison:
    """Сравнить две отправки пояснительной записки."""
    response.headers["Cache-Control"] = comparison.NO_STORE
    saved, attempt = await comparison.compare(session, pid, user, data)
    await dispatch_pdf(session, attempt, enqueue)
    return await _response(session, saved)


@router.get("/{comparison_id}")
async def get_vkr_comparison(
    pid: UUID, comparison_id: UUID, user: BrowserUser, session: DbSession, response: Response
) -> VkrComparison:
    """Прочитать сохранённое сравнение и состояние его PDF."""
    response.headers["Cache-Control"] = comparison.NO_STORE
    return await _response(session, await comparison.get(session, pid, comparison_id, user))


@router.get(
    "/{comparison_id}/pdf",
    response_class=Response,
    responses={
        200: {
            "description": "PDF сравнения записки",
            "content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}},
        },
        404: {"model": ErrorResponse, "description": "PDF сравнения недоступен"},
    },
)
async def download_vkr_comparison_pdf(
    pid: UUID, comparison_id: UUID, user: BrowserUser, session: DbSession, storage: StorageDep
) -> Response:
    """Скачать PDF сравнения двух отправок."""
    saved = await comparison.get(session, pid, comparison_id, user)
    job = await pdf_state.get(session, saved.id)
    if job is None or job.pdf_sha256 is None:
        raise AppError(ErrorCode.NOT_FOUND, "PDF сравнения недоступен", 404)
    try:
        stream = await storage.open_stream(job.pdf_sha256)
    except BlobNotFoundError:
        await pdf_state.missing_artifact(session, job.attempt_id)
        raise AppError(ErrorCode.NOT_FOUND, "PDF сравнения недоступен", 404) from None
    before = VkrComparisonSide.model_validate(saved.result["before"])
    after = VkrComparisonSide.model_validate(saved.result["after"])
    return StreamingResponse(
        stream,
        media_type="application/pdf",
        headers={
            "Cache-Control": comparison.NO_STORE,
            "Content-Disposition": content_disposition(
                f"vkr-{before.number}-{after.number}-diff.pdf",
                attachment=True,
            ),
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/{comparison_id}/pdf/retry")
async def retry_vkr_comparison_pdf(
    pid: UUID,
    comparison_id: UUID,
    data: VkrComparisonRetry,
    user: BrowserUser,
    session: DbSession,
    response: Response,
    enqueue: PdfEnqueue,
) -> VkrComparison:
    """Повторить сборку PDF после сбоя указанной попытки."""
    saved = await comparison.get(session, pid, comparison_id, user, lock=True)
    attempt = await pdf_state.retry(session, saved.id, data.attempt_id)
    await dispatch_pdf(session, attempt, enqueue)
    response.headers["Cache-Control"] = comparison.NO_STORE
    return await _response(session, saved)
