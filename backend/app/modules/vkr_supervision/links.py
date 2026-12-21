"""Подтверждения и действующие связи руководителей с работами."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import delete, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.events import EventPublisher
from app.modules.auth.models import User
from app.modules.profiles import service as profiles
from app.modules.projects import service as projects
from app.modules.projects.models import Project
from app.modules.vkr_activity import service as activity
from app.modules.vkr_activity.schemas import VkrActivity
from app.modules.vkr_submissions import review_state
from app.modules.vkr_submissions.schemas import VkrReviewSummary
from app.modules.vkr_supervision.models import Link, Preview, Supervisor
from app.modules.vkr_supervision.schemas import (
    SupervisedProject,
    SupervisedProjects,
    SupervisorLink,
    SupervisorPreview,
)
from app.modules.vkr_supervision.service import code_hash, public_profile, require_teacher

PREVIEW_LIFETIME = timedelta(minutes=10)


def _require_thesis(project: Project) -> None:
    if project.kind != "vkr":
        raise AppError(ErrorCode.VALIDATION_ERROR, "Руководитель доступен только для ВКР", 422)


async def active_link(
    session: AsyncSession, project_id: UUID, *, lock: bool = False
) -> Link | None:
    """Действующая связь. Для записи защищает её от каскадного удаления аккаунта."""
    statement = (
        select(Link).where(Link.project_id == project_id).execution_options(populate_existing=True)
    )
    if lock:
        statement = statement.with_for_update(read=True)
    return await session.scalar(statement)


async def activity_scope(
    session: AsyncSession, project_id: UUID, user: User, *, lock: bool = False
) -> UUID | None:
    project = await projects.get_project(session, project_id)
    if project is not None and project.kind == "vkr":
        if project.owner_id == user.id:
            return None
        if user.role == "teacher":
            link = await active_link(session, project_id, lock=lock)
            if link is not None and link.supervisor_id == user.id:
                return link.id
    raise AppError(ErrorCode.NOT_FOUND, "Работа ВКР не найдена", 404)


def _link_not_found() -> AppError:
    return AppError(ErrorCode.NOT_FOUND, "Связь с руководителем не найдена", 404)


def _preview_conflict() -> AppError:
    return AppError(
        ErrorCode.ALREADY_EXISTS, "Подтверждение устарело. Откройте предпросмотр снова", 409
    )


async def preview(session: AsyncSession, project: Project, code: str) -> SupervisorPreview:
    _require_thesis(project)
    # Все подтверждения и отвязки одного проекта проходят под одной блокировкой.
    await projects.lock_snapshot_revision(session, project.id)
    digest = code_hash(code)
    supervisor = await session.scalar(
        select(Supervisor).where(Supervisor.code_hash == digest).with_for_update()
    )
    if supervisor is None:
        raise AppError(ErrorCode.NOT_FOUND, "Руководитель по этому коду не найден", 404)

    now = datetime.now(UTC)
    current = await active_link(session, project.id)
    same_pair = (Preview.project_id == project.id, Preview.supervisor_id == supervisor.user_id)
    unused = Preview.confirmed_link_id.is_(None)
    eligible = unused if current is None else or_(unused, Preview.confirmed_link_id == current.id)
    saved = await session.scalar(
        select(Preview)
        .where(*same_pair, Preview.code_hash == digest, Preview.expires_at > now, eligible)
        .order_by(Preview.expires_at.desc())
        .limit(1)
    )
    if saved is None:
        await session.execute(delete(Preview).where(*same_pair, unused))
        saved = Preview(
            id=uuid4(),
            project_id=project.id,
            supervisor_id=supervisor.user_id,
            code_hash=digest,
            expires_at=now + PREVIEW_LIFETIME,
        )
        session.add(saved)

    result = SupervisorPreview(
        profile=public_profile(supervisor), preview_id=saved.id, expires_at=saved.expires_at
    )
    await session.commit()
    return result


async def get_link(session: AsyncSession, project: Project) -> SupervisorLink | None:
    _require_thesis(project)
    result = (
        await session.execute(
            select(Link.id, Supervisor)
            .join(Supervisor, Supervisor.user_id == Link.supervisor_id)
            .where(Link.project_id == project.id)
        )
    ).one_or_none()
    if result is None:
        return None
    return SupervisorLink(link_id=result.id, profile=public_profile(result[1]))


async def confirm(session: AsyncSession, project: Project, preview_id: UUID) -> SupervisorLink:
    _require_thesis(project)
    await projects.lock_snapshot_revision(session, project.id)
    saved = await session.scalar(
        select(Preview).where(Preview.id == preview_id, Preview.project_id == project.id)
    )
    if saved is None:
        raise AppError(ErrorCode.NOT_FOUND, "Предпросмотр руководителя не найден", 404)
    supervisor = await session.get(
        Supervisor, saved.supervisor_id, with_for_update=True, populate_existing=True
    )
    if supervisor is None:
        raise _preview_conflict()
    current = await active_link(session, project.id)
    if saved.confirmed_link_id is not None:
        if current is None or current.id != saved.confirmed_link_id:
            raise _preview_conflict()
        await session.commit()
        return SupervisorLink(link_id=current.id, profile=public_profile(supervisor))
    if saved.expires_at <= datetime.now(UTC) or saved.code_hash != supervisor.code_hash:
        raise _preview_conflict()
    if current is not None and current.supervisor_id != supervisor.user_id:
        raise AppError(ErrorCode.ALREADY_EXISTS, "У этой работы уже есть руководитель", 409)

    if current is None:
        current = Link(id=uuid4(), project_id=project.id, supervisor_id=supervisor.user_id)
        session.add(current)
    saved.confirmed_link_id = current.id
    await session.commit()
    return SupervisorLink(link_id=current.id, profile=public_profile(supervisor))


async def list_projects(
    session: AsyncSession, user: User, before: UUID | None, limit: int
) -> SupervisedProjects:
    require_teacher(user)
    user_links = select(Link).where(Link.supervisor_id == user.id)
    if before is not None:
        anchor = await session.scalar(user_links.where(Link.id == before))
        if anchor is None:
            raise _link_not_found()
        user_links = user_links.where(
            tuple_(Link.created_at, Link.id) < tuple_(anchor.created_at, anchor.id)
        )
    rows = list(
        await session.scalars(
            user_links.order_by(Link.created_at.desc(), Link.id.desc()).limit(limit + 1)
        )
    )
    page = rows[:limit]
    project_ids = {link.project_id for link in page}
    metadata = await projects.get_project_metadata(session, project_ids)
    summaries = await review_state.summaries(session, project_ids)
    unread = await activity.summaries(
        session, user.id, project_ids, link_ids=[link.id for link in page]
    )
    people = await profiles.get_profiles(session, {item.owner_id for item in metadata.values()})
    items: list[SupervisedProject] = []
    for link in page:
        project = metadata.get(link.project_id)
        if project is None:
            continue
        profile = people.get(project.owner_id)
        full_name = (
            " ".join(
                part
                for part in (profile.last_name, profile.first_name, profile.middle_name)
                if part
            )
            if profile is not None
            else ""
        )
        items.append(
            SupervisedProject(
                link_id=link.id,
                project_id=link.project_id,
                title=project.title,
                student_full_name=full_name,
                student_group=profile.group_name if profile else "",
                activity=unread.get(link.project_id, VkrActivity()),
                **summaries.get(link.project_id, VkrReviewSummary()).model_dump(),
            )
        )
    return SupervisedProjects(items=items, has_more=len(rows) > limit)


async def _unlink(
    session: AsyncSession,
    project_id: UUID,
    link_id: UUID,
    events: EventPublisher,
    *,
    supervisor_id: UUID | None = None,
) -> None:
    await projects.lock_snapshot_revision(session, project_id)
    statement = delete(Link).where(Link.id == link_id, Link.project_id == project_id)
    if supervisor_id is not None:
        statement = statement.where(Link.supervisor_id == supervisor_id)
    recipient_id = await session.scalar(statement.returning(Link.supervisor_id))
    if recipient_id is None:
        raise _link_not_found()
    # Запоздавшие подтверждения, которые ещё не применялись, тоже не восстановят связь.
    await session.execute(
        delete(Preview).where(Preview.project_id == project_id, Preview.confirmed_link_id.is_(None))
    )
    await session.commit()
    await activity.signal(events, recipient_id)


async def unlink_by_owner(
    session: AsyncSession, project: Project, link_id: UUID, events: EventPublisher
) -> None:
    _require_thesis(project)
    await _unlink(session, project.id, link_id, events)


async def unlink_by_supervisor(
    session: AsyncSession, user: User, link_id: UUID, events: EventPublisher
) -> None:
    require_teacher(user)
    project_id = await session.scalar(
        select(Link.project_id).where(Link.id == link_id, Link.supervisor_id == user.id)
    )
    if project_id is None:
        raise _link_not_found()
    await _unlink(session, project_id, link_id, events, supervisor_id=user.id)
