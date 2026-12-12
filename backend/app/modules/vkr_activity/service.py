"""Запись событий проверки и счётчики для участника."""

from collections.abc import Collection
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.events import EventPublisher, EventType, VkrActivityUpdatedData
from app.modules.projects import service as projects
from app.modules.vkr_activity.models import Activity
from app.modules.vkr_activity.schemas import ActivityKind, VkrActivity


async def signal(events: EventPublisher, recipient_id: UUID) -> None:
    await events.publish(recipient_id, EventType.VKR_ACTIVITY_UPDATED, VkrActivityUpdatedData())


async def commit_event(
    session: AsyncSession,
    events: EventPublisher,
    project_id: UUID,
    kind: ActivityKind,
    actor_id: UUID,
    *,
    recipient_id: UUID | None = None,
    link_id: UUID | None = None,
) -> None:
    """Вызывается под блокировкой проекта, чтобы номера следовали порядку фиксации."""
    if recipient_id is None:
        project = await projects.get_project(session, project_id)
        assert project is not None
        recipient_id = project.owner_id
    if recipient_id == actor_id:
        await session.commit()
        return
    session.add(
        Activity(project_id=project_id, recipient_id=recipient_id, link_id=link_id, kind=kind)
    )
    await session.commit()
    await signal(events, recipient_id)


async def summaries(
    session: AsyncSession,
    recipient_id: UUID,
    project_ids: Collection[UUID],
    *,
    link_ids: Collection[UUID] = (),
) -> dict[UUID, VkrActivity]:
    if not project_ids:
        return {}
    totals = (
        select(
            Activity.project_id,
            func.count().filter(Activity.kind == "submissions").label("submissions"),
            func.count().filter(Activity.kind == "comments").label("comments"),
            func.count().filter(Activity.kind == "statuses").label("statuses"),
            func.max(Activity.position).label("last_position"),
        )
        .where(
            Activity.recipient_id == recipient_id,
            Activity.project_id.in_(project_ids),
            Activity.link_id.in_(link_ids) if link_ids else Activity.link_id.is_(None),
        )
        .group_by(Activity.project_id)
        .subquery()
    )
    rows = await session.execute(
        select(totals, Activity.cursor).join(Activity, Activity.position == totals.c.last_position)
    )
    return {
        row.project_id: VkrActivity(
            submissions=row.submissions,
            comments=row.comments,
            statuses=row.statuses,
            cursor=row.cursor,
        )
        for row in rows
    }


async def mark_read(
    session: AsyncSession,
    events: EventPublisher,
    project_id: UUID,
    recipient_id: UUID,
    link_id: UUID | None,
    through: UUID,
) -> None:
    scope = (
        Activity.project_id == project_id,
        Activity.recipient_id == recipient_id,
        Activity.link_id == link_id,
    )
    position = await session.scalar(
        select(Activity.position).where(*scope, Activity.cursor == through)
    )
    if position is None:
        return
    await session.execute(delete(Activity).where(*scope, Activity.position <= position))
    await session.commit()
    await signal(events, recipient_id)
