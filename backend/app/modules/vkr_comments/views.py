"""Руководитель сверяет фрагмент с отправкой, владелец видит ещё и черновик."""

import asyncio
from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.modules.auth.models import User
from app.modules.projects import service as projects
from app.modules.vkr_comments import service
from app.modules.vkr_comments.anchors import locate
from app.modules.vkr_comments.models import Comment, Reply
from app.modules.vkr_comments.schemas import (
    Anchor,
    CommentDetail,
    CommentOut,
    CommentPage,
    Fragment,
    Position,
    ReplyOut,
)
from app.modules.vkr_proposals.snapshot import SnapshotFile
from app.modules.vkr_submissions import service as submissions
from app.modules.vkr_submissions.snapshot_files import submitted_files


async def access(session: AsyncSession, pid: UUID, user: User, *, token: bool) -> bool:
    await submissions.check_access(session, pid, user)
    owner = await projects.get_owned_project(session, pid, user.id) is not None
    if token and not owner:
        raise AppError(ErrorCode.FORBIDDEN, "Войдите на сайте как руководитель", 403)
    return owner


def position(fragment: Fragment | None, files: dict[UUID, SnapshotFile]) -> Position:
    if fragment is None:
        return Position(state="unmapped")
    file = files.get(fragment.file_id)
    if not file or file.info.role != "source" or file.content is None:
        return Position(state="missing")
    return locate(fragment, file.info.path, file.info.version, file.content)


async def render(
    session: AsyncSession, pid: UUID, rows: Sequence[Comment], owner: bool
) -> list[CommentOut]:
    if not rows:
        return []
    latest = await submissions.latest_submission(session, pid)
    if latest is None:
        raise submissions.not_found()
    anchors = [Anchor.model_validate(row.anchor) for row in rows]
    ids = {item.fragment.file_id for item in anchors if item.fragment}
    saved = await submitted_files(session, latest.id, file_ids=ids)
    frozen = {file.file_id: file for file in saved.values() if file.file_id}
    current = {}
    if owner and ids:
        files = await projects.source_files_by_id(session, pid, ids)
        current = {file.id: SnapshotFile.from_file(file, True) for file in files}

    def results() -> list[CommentOut]:
        items = []
        for row, anchor in zip(rows, anchors, strict=True):
            fragment = anchor.fragment
            submitted = position(fragment, frozen)
            draft = position(fragment, current) if owner else None
            items.append(
                CommentOut(
                    id=row.id,
                    submission_id=row.submission_id,
                    created_at=row.created_at,
                    author_deleted=row.author_id is None,
                    text=row.text,
                    suggestion=row.suggestion,
                    status=row.status,
                    target=anchor.target,
                    section_id=anchor.section_id,
                    latest_submission_id=latest.id,
                    submitted=submitted,
                    draft=draft,
                    can_apply=bool(
                        draft
                        and draft.version
                        and fragment
                        and fragment.unique
                        and row.suggestion
                        and not row.changeset_id
                        and row.status != "closed"
                    ),
                )
            )
        return items

    return await asyncio.to_thread(results)


async def page(
    session: AsyncSession, pid: UUID, user: User, before: UUID | None, limit: int, *, token: bool
) -> CommentPage:
    owner = await access(session, pid, user, token=token)
    query = select(Comment).where(Comment.project_id == pid)
    if before:
        cursor = await service.find(session, pid, before)
        query = query.where(tuple_(Comment.created_at, Comment.id) < (cursor.created_at, cursor.id))
    rows = (
        await session.scalars(
            query.order_by(Comment.created_at.desc(), Comment.id.desc()).limit(limit + 1)
        )
    ).all()
    return CommentPage(
        items=await render(session, pid, rows[:limit], owner), has_more=len(rows) > limit
    )


async def detail(
    session: AsyncSession, pid: UUID, cid: UUID, user: User, *, token: bool = False
) -> CommentDetail:
    owner = await access(session, pid, user, token=token)
    row = await service.find(session, pid, cid)
    [item] = await render(session, pid, [row], owner)
    replies = await session.scalars(
        select(Reply).where(Reply.comment_id == cid).order_by(Reply.created_at, Reply.id)
    )
    return CommentDetail(
        **item.model_dump(),
        replies=[
            ReplyOut(
                id=reply.id,
                text=reply.text,
                created_at=reply.created_at,
                author_deleted=reply.author_id is None,
                by_supervisor=reply.by_supervisor,
            )
            for reply in replies
        ],
    )
