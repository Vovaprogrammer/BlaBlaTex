"""HTTP-интерфейс сравнения отправок ВКР."""

from uuid import UUID

from fastapi import APIRouter, Response

from app.core.db import DbSession
from app.core.errors import ErrorResponse, not_implemented
from app.modules.auth.dependencies import BrowserUser
from app.modules.vkr_submissions import comparison
from app.modules.vkr_submissions.comparison_schemas import (
    VkrComparison,
    VkrComparisonRequest,
    VkrComparisonRetry,
)

router = APIRouter(prefix="/projects/{pid}/vkr/comparisons", tags=["vkr"])


@router.post(
    "",
    responses={409: {"model": ErrorResponse, "description": "Нет пары по умолчанию"}},
)
async def compare_vkr_submissions(
    pid: UUID, data: VkrComparisonRequest, user: BrowserUser, session: DbSession, response: Response
) -> VkrComparison:
    """Сравнить две отправки пояснительной записки."""
    response.headers["Cache-Control"] = comparison.NO_STORE
    return comparison.output(await comparison.compare(session, pid, user, data))


@router.get("/{comparison_id}")
async def get_vkr_comparison(
    pid: UUID, comparison_id: UUID, user: BrowserUser, session: DbSession, response: Response
) -> VkrComparison:
    """Прочитать сохранённое сравнение и состояние его PDF."""
    response.headers["Cache-Control"] = comparison.NO_STORE
    return comparison.output(await comparison.get(session, pid, comparison_id, user))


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
    pid: UUID, comparison_id: UUID, user: BrowserUser
) -> Response:
    """Скачать PDF сравнения двух отправок."""
    raise not_implemented()


@router.post("/{comparison_id}/pdf/retry")
async def retry_vkr_comparison_pdf(
    pid: UUID, comparison_id: UUID, data: VkrComparisonRetry, user: BrowserUser
) -> VkrComparison:
    """Повторить сборку PDF после сбоя указанной попытки."""
    raise not_implemented()
