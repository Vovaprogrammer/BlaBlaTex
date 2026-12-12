"""Запись замечаний к неизменяемым отправкам."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.storage import Storage
from app.modules.auth.models import User
from app.modules.builds.compiler import CompilerClient
from app.modules.vkr_comments import anchors
from app.modules.vkr_comments.models import Comment
from app.modules.vkr_comments.schemas import CreateComment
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
) -> Comment:
    await require_supervisor(session, pid, user, data.link_id)
    anchor = await anchors.bind(
        session, pid, data.submission_id, user, data.target, storage, compiler
    )
    # За время ожидания компилятора связь могла измениться.
    await require_supervisor(session, pid, user, data.link_id, lock=True)
    row = Comment(
        project_id=pid,
        submission_id=data.submission_id,
        author_id=user.id,
        text=data.text,
        anchor=anchor.model_dump(mode="json"),
    )
    session.add(row)
    await session.commit()
    return row
