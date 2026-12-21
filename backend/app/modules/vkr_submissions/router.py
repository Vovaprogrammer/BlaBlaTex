"""HTTP-интерфейс отправок ВКР."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Response
from fastapi.responses import StreamingResponse

from app.core.db import DbSession
from app.core.errors import AppError, ErrorCode
from app.core.events import ActivityEventsDep
from app.core.http import content_disposition
from app.core.storage import BlobNotFoundError, StorageDep
from app.modules.auth.dependencies import BrowserUser
from app.modules.builds.dependencies import ApiCompiler
from app.modules.projects.dependencies import BrowserOwnedProject
from app.modules.templates.dependencies import Templates
from app.modules.vkr_submissions import review, service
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
_NO_STORE = "private, no-store"


@router.post("", status_code=201, responses={200: {"model": VkrSubmission}})
async def create_vkr_submission(
    project: BrowserOwnedProject,
    data: VkrSubmissionRequest,
    response: Response,
    session: DbSession,
    storage: StorageDep,
    templates: Templates,
    events: ActivityEventsDep,
    compiler: ApiCompiler,
) -> VkrSubmission:
    """Отправить собранную редакцию ВКР руководителю."""
    result, created = await service.create_submission(
        session, project, data, storage, templates, events, compiler
    )
    response.status_code = 201 if created else 200
    response.headers["Cache-Control"] = _NO_STORE
    return result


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
    response.headers["Cache-Control"] = _NO_STORE
    return await service.list_submissions(session, pid, user, before, limit)


@router.get("/{sid}")
async def get_vkr_submission(
    pid: UUID, sid: UUID, user: BrowserUser, response: Response, session: DbSession
) -> VkrSubmission:
    """Прочитать отправленную версию и карту её глав."""
    response.headers["Cache-Control"] = _NO_STORE
    return await service.get_detail(session, pid, sid, user)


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
    storage: StorageDep,
    document: SubmittedDocument = "main",
) -> Response:
    """Скачать зафиксированный PDF записки или презентации."""
    pdf = await service.get_pdf(session, pid, sid, user, document)
    try:
        stream = await storage.open_stream(pdf.pdf_sha256)
    except BlobNotFoundError:
        raise AppError(ErrorCode.NOT_FOUND, "Файл отправки не найден", 404) from None
    return StreamingResponse(
        stream,
        media_type="application/pdf",
        headers={
            "Cache-Control": _NO_STORE,
            "Content-Disposition": content_disposition(pdf.filename),
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{sid}/report")
async def get_vkr_submission_report(
    pid: UUID, sid: UUID, user: BrowserUser, response: Response, session: DbSession
) -> VkrSubmissionReport:
    """Скачать JSON-отчёт проверок этой отправки."""
    submission = await service.get_submission(session, pid, sid, user)
    response.headers["Cache-Control"] = _NO_STORE
    response.headers["Content-Disposition"] = content_disposition(
        f"vkr-{submission.number}-checks.json", attachment=True
    )
    return VkrSubmissionReport.model_validate(submission.report)


@router.put("/{sid}/review")
async def review_vkr_submission(
    pid: UUID,
    sid: UUID,
    data: VkrReviewRequest,
    user: BrowserUser,
    session: DbSession,
    response: Response,
    events: ActivityEventsDep,
) -> VkrSubmissionDecision:
    """Принять отправленную версию или вернуть её на доработку."""
    response.headers["Cache-Control"] = _NO_STORE
    return await review.decide(session, pid, sid, user, data, events)


@router.put("/{sid}/chapters/{section_id}/ok")
async def mark_vkr_chapter_ok(
    pid: UUID,
    sid: UUID,
    section_id: str,
    data: VkrChapterOkRequest,
    user: BrowserUser,
    session: DbSession,
    response: Response,
    events: ActivityEventsDep,
) -> VkrChapterReview:
    """Поставить отметку «глава ок» на отправленной редакции."""
    response.headers["Cache-Control"] = _NO_STORE
    return await review.mark_ok(session, pid, sid, section_id, user, data.link_id, events)
