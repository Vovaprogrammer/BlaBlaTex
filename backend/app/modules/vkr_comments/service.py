"""Запись замечаний к неизменяемым отправкам."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode, request_error
from app.core.events import EventPublisher
from app.core.storage import Storage
from app.modules.auth.models import User
from app.modules.builds.compiler import CompilerClient
from app.modules.projects import service as projects
from app.modules.projects.history import Writer
from app.modules.vkr_activity import service as activity
from app.modules.vkr_comments import anchors
from app.modules.vkr_comments.models import Comment, Reply
from app.modules.vkr_comments.schemas import (
    AddReply,
    Anchor,
    ApplySuggestion,
    CreateComment,
    PdfPoint,
    SetStatus,
)
from app.modules.vkr_submissions import service as submissions
from app.modules.vkr_supervision.links import active_link


async def require_supervisor(
    session: AsyncSession, pid: UUID, user: User, link_id: UUID, *, lock: bool = False
) -> None:
    link = await active_link(session, pid, lock=lock)
    if (
        user.role != "teacher"
        or link is None
        or link.supervisor_id != user.id
        or link.id != link_id
    ):
        raise submissions.not_found()


async def create(
    session: AsyncSession,
    pid: UUID,
    user: User,
    data: CreateComment,
    storage: Storage,
    compiler: CompilerClient | None,
    events: EventPublisher,
) -> Comment:
    await require_supervisor(session, pid, user, data.link_id)
    anchor = await anchors.bind(
        session, pid, data.submission_id, user, data.target, storage, compiler
    )
    # За время ожидания компилятора связь могла измениться.
    await projects.lock_snapshot_revision(session, pid)
    await require_supervisor(session, pid, user, data.link_id, lock=True)
    if data.suggestion is not None and not (
        isinstance(data.target, PdfPoint) and data.target.quote and data.target.quote.strip()
    ):
        raise request_error(["body", "target", "quote"], "Укажите заменяемую фразу в PDF")
    row = Comment(
        project_id=pid,
        submission_id=data.submission_id,
        author_id=user.id,
        text=data.text,
        suggestion=data.suggestion,
        anchor=anchor.model_dump(mode="json"),
    )
    session.add(row)
    await activity.commit_event(session, events, pid, "comments", user.id)
    return row


def conflict() -> AppError:
    return AppError(
        ErrorCode.REVIEW_CONFLICT, "Замечание или текст изменились. Обновите страницу", 409
    )


async def find(session: AsyncSession, pid: UUID, cid: UUID, *, lock: bool = False) -> Comment:
    query = select(Comment).where(Comment.project_id == pid, Comment.id == cid)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    row = await session.scalar(query)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, "Замечание не найдено", 404)
    return row


async def update(
    session: AsyncSession,
    pid: UUID,
    cid: UUID,
    user: User,
    data: AddReply | SetStatus,
    events: EventPublisher,
) -> None:
    owner = await projects.get_owned_project(session, pid, user.id)
    if owner is None:
        if data.link_id is None:
            raise submissions.not_found()
        await require_supervisor(session, pid, user, data.link_id)
    await projects.lock_snapshot_revision(session, pid)
    if owner is None and data.link_id is not None:
        await require_supervisor(session, pid, user, data.link_id, lock=True)
    row = await find(session, pid, cid, lock=True)
    if isinstance(data, AddReply):
        session.add(
            Reply(comment_id=cid, author_id=user.id, text=data.text, by_supervisor=owner is None)
        )
    else:
        if (owner is not None) != (data.status == "fixed"):
            raise AppError(ErrorCode.FORBIDDEN, "Эту отметку ставит другой участник", 403)
        if data.status == "fixed" and row.status == "closed":
            raise conflict()
        if row.status == data.status:
            return
        row.status = data.status

    kind = "comments" if isinstance(data, AddReply) else "statuses"
    if owner is None:
        await activity.commit_event(session, events, pid, kind, user.id)
    elif (link := await active_link(session, pid, lock=True)) is not None:
        await activity.commit_event(
            session, events, pid, kind, user.id, recipient_id=link.supervisor_id, link_id=link.id
        )
    else:
        await session.commit()


async def apply(
    session: AsyncSession,
    pid: UUID,
    cid: UUID,
    user: User,
    data: ApplySuggestion,
    events: EventPublisher,
) -> UUID:
    if await projects.get_owned_project(session, pid, user.id) is None:
        raise submissions.not_found()
    await projects.lock_snapshot_revision(session, pid)
    row = await find(session, pid, cid, lock=True)
    if row.changeset_id is not None:
        return row.changeset_id
    fragment = Anchor.model_validate(row.anchor).fragment
    suggestion = row.suggestion
    if row.status == "closed" or not fragment or not fragment.unique or suggestion is None:
        raise conflict()
    file = await projects.get_file(session, fragment.file_id)
    if (
        file is None
        or file.project_id != pid
        or file.version != data.version
        or file.content is None
        or file.role != "source"
    ):
        raise conflict()

    def replace(current: str | None) -> str:
        if (
            current is None
            or (start := anchors.unique_offset(current, fragment.phrase)) is None
            or not anchors.matches_edges(current, start, fragment)
        ):
            raise conflict()
        return current.replace(fragment.phrase, suggestion, 1)

    row.changeset_id, change = await projects.apply_proposal_text(
        session, Writer(events, "user", user.id), pid, file.path, file.id, replace
    )
    await session.commit()
    await change.publish()
    return row.changeset_id
