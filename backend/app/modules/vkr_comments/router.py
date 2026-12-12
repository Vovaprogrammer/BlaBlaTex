"""Замечания к отправкам ВКР и ответы участников."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response

from app.core.db import DbSession
from app.core.events import ActivityEventsDep, EventsDep
from app.core.storage import StorageDep
from app.modules.auth.dependencies import BrowserUser, CurrentPrincipal
from app.modules.builds.dependencies import ApiCompiler, start_synctex_request
from app.modules.vkr_comments import service, views
from app.modules.vkr_comments.schemas import (
    AddReply,
    Applied,
    ApplySuggestion,
    CommentDetail,
    CommentPage,
    CreateComment,
    PdfPoint,
    SetStatus,
)


def no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(
    prefix="/projects/{pid}/vkr/comments", tags=["vkr"], dependencies=[Depends(no_store)]
)


@router.post("", status_code=201)
async def create_vkr_comment(
    pid: UUID,
    data: CreateComment,
    user: BrowserUser,
    session: DbSession,
    storage: StorageDep,
    compiler: ApiCompiler,
    request: Request,
    events: ActivityEventsDep,
) -> CommentDetail:
    """Оставить замечание к отправленной версии."""
    if isinstance(data.target, PdfPoint):
        await start_synctex_request(request, user, session)
    row = await service.create(session, pid, user, data, storage, compiler, events)
    return await views.detail(session, pid, row.id, user)


@router.get("")
async def list_vkr_comments(
    pid: UUID,
    principal: CurrentPrincipal,
    session: DbSession,
    before: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> CommentPage:
    """Перечислить замечания ко всем версиям от новых к старым."""
    return await views.page(
        session, pid, principal.user, before, limit, token=principal.via == "token"
    )


@router.get("/{cid}")
async def get_vkr_comment(
    pid: UUID, cid: UUID, principal: CurrentPrincipal, session: DbSession
) -> CommentDetail:
    """Прочитать замечание вместе с ответами."""
    return await views.detail(session, pid, cid, principal.user, token=principal.via == "token")


@router.post("/{cid}/replies", status_code=201)
async def reply_to_vkr_comment(
    pid: UUID,
    cid: UUID,
    data: AddReply,
    user: BrowserUser,
    session: DbSession,
    events: ActivityEventsDep,
) -> CommentDetail:
    """Добавить ответ от имени студента или руководителя."""
    await service.update(session, pid, cid, user, data, events)
    return await views.detail(session, pid, cid, user)


@router.put("/{cid}/status")
async def set_vkr_comment_status(
    pid: UUID,
    cid: UUID,
    data: SetStatus,
    user: BrowserUser,
    session: DbSession,
    events: ActivityEventsDep,
) -> CommentDetail:
    """Отметить исправление, закрыть или открыть замечание снова."""
    await service.update(session, pid, cid, user, data, events)
    return await views.detail(session, pid, cid, user)


@router.post("/{cid}/apply")
async def apply_vkr_suggestion(
    pid: UUID,
    cid: UUID,
    data: ApplySuggestion,
    user: BrowserUser,
    session: DbSession,
    events: EventsDep,
) -> Applied:
    """Применить предложенную формулировку в подтверждённой редакции черновика."""
    return Applied(changeset_id=await service.apply(session, pid, cid, user, data, events))
