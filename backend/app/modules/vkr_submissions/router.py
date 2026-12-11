"""HTTP-интерфейс отправок ВКР."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Response

from app.core.db import DbSession
from app.core.errors import not_implemented
from app.modules.auth.dependencies import BrowserUser
from app.modules.projects.dependencies import BrowserOwnedProject
from app.modules.vkr_submissions.schemas import (
    SubmittedDocument,
    VkrChapterOkRequest,
    VkrChapterReview,
    VkrReviewRequest,
    VkrSubmission,
    VkrSubmissionDecision,
    VkrSubmissionReport,
    VkrSubmissionRequest,
    VkrSubmissions,
)

router = APIRouter(prefix="/projects/{pid}/vkr/submissions", tags=["vkr"])


@router.post("", status_code=201, responses={200: {"model": VkrSubmission}})
async def create_vkr_submission(
    project: BrowserOwnedProject, data: VkrSubmissionRequest, response: Response, session: DbSession
) -> VkrSubmission:
    """Отправить собранную редакцию ВКР руководителю."""
    raise not_implemented()


@router.get("")
async def list_vkr_submissions(
    pid: UUID,
    user: BrowserUser,
    response: Response,
    session: DbSession,
    before: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> VkrSubmissions:
    """Перечислить отправки работы от новых к старым."""
    raise not_implemented()


@router.get("/{sid}")
async def get_vkr_submission(
    pid: UUID, sid: UUID, user: BrowserUser, response: Response, session: DbSession
) -> VkrSubmission:
    """Прочитать отправленную версию и карту её глав."""
    raise not_implemented()


@router.get(
    "/{sid}/pdf",
    response_class=Response,
    responses={
        200: {
            "description": "PDF выбранного документа отправки",
            "content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
async def get_vkr_submission_pdf(
    pid: UUID,
    sid: UUID,
    user: BrowserUser,
    session: DbSession,
    document: SubmittedDocument = "main",
) -> Response:
    """Скачать зафиксированный PDF записки или презентации."""
    raise not_implemented()


@router.get("/{sid}/report")
async def get_vkr_submission_report(
    pid: UUID, sid: UUID, user: BrowserUser, response: Response, session: DbSession
) -> VkrSubmissionReport:
    """Скачать JSON-отчёт проверок этой отправки."""
    raise not_implemented()


@router.put("/{sid}/review")
async def review_vkr_submission(
    pid: UUID, sid: UUID, data: VkrReviewRequest, user: BrowserUser, session: DbSession
) -> VkrSubmissionDecision:
    """Принять отправленную версию или вернуть её на доработку."""
    raise not_implemented()


@router.put("/{sid}/chapters/{section_id}/ok")
async def mark_vkr_chapter_ok(
    pid: UUID,
    sid: UUID,
    section_id: str,
    data: VkrChapterOkRequest,
    user: BrowserUser,
    session: DbSession,
) -> VkrChapterReview:
    """Поставить отметку «глава ок» на отправленной редакции."""
    raise not_implemented()
