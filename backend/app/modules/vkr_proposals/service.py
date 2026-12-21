"""Снимки и приватная выдача черновых предложений ВКР."""

import asyncio
from collections.abc import Awaitable, Callable
from uuid import UUID

from sqlalchemy import delete, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer
from taskiq.exceptions import SendTaskError

from app.core.config import Settings
from app.core.errors import AppError, ErrorCode, request_error
from app.core.events import EventPublisher, EventType, VkrProposalStatus, VkrProposalUpdatedData
from app.core.pagination import split_page
from app.modules.llm import service as llm
from app.modules.materials import service as materials
from app.modules.profiles import service as profiles
from app.modules.profiles.schemas import ProfileOut
from app.modules.projects import service as projects
from app.modules.projects.history import ProjectChange, Writer
from app.modules.projects.models import Project
from app.modules.templates import service as template_service
from app.modules.templates.registry import Registry
from app.modules.vkr_ai import queue
from app.modules.vkr_proposals import snapshot_store
from app.modules.vkr_proposals.models import Proposal, ProposalBlob
from app.modules.vkr_proposals.schemas import (
    VkrProposal,
    VkrProposalBuild,
    VkrProposalCreate,
    VkrProposalHunk,
    VkrProposalHunkDecision,
    VkrProposalInfo,
    VkrProposalList,
)
from app.modules.vkr_proposals.snapshot import MaterialContext, Snapshot, SnapshotFile, apply_hunk

Enqueue = Callable[[UUID], Awaitable[None]]
ENQUEUE_TIMEOUT_S = 5


def require_thesis(project: Project) -> None:
    if project.kind != "vkr":
        raise AppError(ErrorCode.NOT_FOUND, projects.PROJECT_NOT_FOUND_MESSAGE, 404)


def not_found() -> AppError:
    return AppError(ErrorCode.NOT_FOUND, "Предложение не найдено.", 404)


async def create(
    session: AsyncSession,
    project: Project,
    data: VkrProposalCreate,
    settings: Settings,
    templates: Registry,
    enqueue: Enqueue,
) -> VkrProposalInfo:
    require_thesis(project)
    text = data.text.strip()
    if not text or "\x00" in text:
        raise request_error(["body", "text"], "Введите текст запроса без нулевых символов.")
    if data.section_id is not None and "\x00" in data.section_id:
        raise request_error(["body", "section_id"], "Укажите допустимый раздел.")
    await llm.ensure_quota(session, project.owner_id, settings)
    base_revision = await projects.lock_snapshot_revision(session, project.id)
    rows = await projects.list_snapshot_files(session, project.id, include_folders=True)
    material_rows = await materials.statuses(
        session, [file.id for file, _ in rows if file.role == "material"]
    )
    files = {}
    for file, in_build in rows:
        snapshot_file = SnapshotFile.from_file(file, in_build)
        material = material_rows.get(file.id)
        if material is not None:
            snapshot_file.material = MaterialContext.model_validate(material, from_attributes=True)
        files[file.path] = snapshot_file
    profile = await profiles.get_profile(session, project.owner_id)
    template = templates.get(project.template_slug)
    snapshot = Snapshot(
        main=project.main_file,
        engine=project.engine,
        total_bytes=await projects.project_size(session, project.id),
        profile=ProfileOut.model_validate(profile, from_attributes=True),
        guide=template_service.template_guide(template.manifest, project.fields)
        if template
        else None,
    )
    row = Proposal(
        project_id=project.id,
        base_revision=base_revision,
        request_text=text,
        section_id=data.section_id,
        status="queued",
        snapshot=snapshot.model_dump(mode="json", exclude={"files"}),
    )
    session.add(row)
    await session.flush()
    await snapshot_store.save(session, row.id, files)
    hashes = {file.sha256 for file in files.values() if file.sha256 is not None}
    session.add_all(ProposalBlob(proposal_id=row.id, sha256=sha256) for sha256 in hashes)
    info = _info(row, await queue.positions(session, project.owner_id))
    await session.commit()
    try:
        async with asyncio.timeout(ENQUEUE_TIMEOUT_S):
            await enqueue(row.id)
    except (TimeoutError, SendTaskError) as error:
        # Redis мог ответить поздно. Уже взятый воркером прогон считается принятым.
        removed = await session.scalar(
            delete(Proposal)
            .where(Proposal.id == row.id, Proposal.status == "queued")
            .returning(Proposal.id)
        )
        await session.commit()
        if removed is not None:
            raise AppError(
                ErrorCode.INTERNAL, "Очередь предложений сейчас недоступна.", 500
            ) from error
    return info


def _info(row: Proposal, positions: dict[UUID, int]) -> VkrProposalInfo:
    info = VkrProposalInfo.model_validate(row, from_attributes=True)
    if row.status == "queued":
        info.queue_position = positions.get(row.id)
    return info


async def list_proposals(
    session: AsyncSession, project: Project, before: UUID | None, limit: int
) -> VkrProposalList:
    require_thesis(project)
    query = select(Proposal).where(Proposal.project_id == project.id)
    if before is not None:
        cursor = await session.scalar(query.where(Proposal.id == before))
        if cursor is None:
            raise request_error(["query", "before"], "Предложение в этом проекте не найдено.")
        query = query.where(
            tuple_(Proposal.created_at, Proposal.id) < (cursor.created_at, cursor.id)
        )
    rows = (
        await session.scalars(
            query.order_by(Proposal.created_at.desc(), Proposal.id.desc())
            .limit(limit + 1)
            .with_for_update(read=True)
        )
    ).all()
    page, has_more = split_page(rows, limit)
    positions = await queue.positions(session, project.owner_id)
    return VkrProposalList(
        items=[_info(row, positions) for row in page],
        has_more=has_more,
    )


async def details(session: AsyncSession, project: Project, proposal_id: UUID) -> VkrProposal:
    require_thesis(project)
    row = await session.scalar(
        select(Proposal)
        .where(Proposal.project_id == project.id, Proposal.id == proposal_id)
        .options(undefer(Proposal.hunks))
        .with_for_update(read=True)
    )
    if row is None:
        raise not_found()
    info = _info(row, await queue.positions(session, project.owner_id))
    return VkrProposal(
        **info.model_dump(),
        summary=row.summary,
        error=row.error,
        build=VkrProposalBuild.model_validate(row.build) if row.build is not None else None,
        hunks=[VkrProposalHunk.model_validate(item) for item in row.hunks],
    )


async def preview(session: AsyncSession, project: Project, proposal_id: UUID) -> bytes:
    require_thesis(project)
    data = await session.scalar(
        select(Proposal.preview).where(
            Proposal.project_id == project.id, Proposal.id == proposal_id
        )
    )
    if data is None:
        raise AppError(ErrorCode.NOT_FOUND, "Черновой PDF пока недоступен.", 404)
    return data


async def decide_hunk(
    session: AsyncSession,
    project: Project,
    proposal_id: UUID,
    hunk_id: UUID,
    data: VkrProposalHunkDecision,
    events: EventPublisher,
) -> VkrProposalHunk:
    require_thesis(project)
    project_id = project.id
    # Как при удалении проекта: сначала строка проекта, затем строка предложения.
    if data.decision == "accept":
        await projects.lock_snapshot_revision(session, project_id)
    row = await session.scalar(
        select(Proposal)
        .where(Proposal.project_id == project_id, Proposal.id == proposal_id)
        .options(undefer(Proposal.hunks))
        .with_for_update()
    )
    if row is None:
        raise not_found()
    hunks = [VkrProposalHunk.model_validate(item) for item in row.hunks]
    index = next((index for index, hunk in enumerate(hunks) if hunk.id == hunk_id), None)
    if index is None:
        raise AppError(ErrorCode.NOT_FOUND, "Фрагмент предложения не найден.", 404)
    hunk = hunks[index]
    decision_status = "accepted" if data.decision == "accept" else "rejected"
    if hunk.status == decision_status:
        await session.commit()
        return hunk
    if hunk.status != "pending":
        raise _decision_conflict(hunk)

    change: ProjectChange | None = None
    if data.decision == "reject":
        hunk.status = "rejected"
    else:
        base = await snapshot_store.get(session, proposal_id, hunk.path)
        writer = Writer(events, "ai", project.owner_id)
        try:
            async with session.begin_nested():
                changeset_id, change = await projects.apply_proposal_text(
                    session,
                    writer,
                    project_id,
                    hunk.path,
                    base.file_id if base else None,
                    lambda current: apply_hunk(hunk, base.content if base else None, current),
                )
        except AppError as error:
            if error.code not in {ErrorCode.PROPOSAL_CONFLICT, ErrorCode.ALREADY_EXISTS}:
                raise
            hunk.status = "stale"
        else:
            hunk.status = "accepted"
            hunk.changeset_id = changeset_id
    row.hunks = [item.model_dump(mode="json") for item in hunks]
    await session.commit()
    if change is not None:
        await change.publish()
    await publish(events, project_id, proposal_id, row.status)
    if hunk.status == "stale":
        raise _decision_conflict(hunk)
    return hunk


def _decision_conflict(hunk: VkrProposalHunk) -> AppError:
    message = (
        "Исходный фрагмент изменился. Запросите новое предложение."
        if hunk.status == "stale"
        else "Решение по этому фрагменту уже сохранено."
    )
    return AppError(
        ErrorCode.PROPOSAL_CONFLICT,
        message,
        409,
        {"hunk_id": str(hunk.id), "status": hunk.status},
    )


async def publish(
    events: EventPublisher, project_id: UUID, proposal_id: UUID, status: VkrProposalStatus
) -> None:
    await events.publish(
        project_id,
        EventType.VKR_PROPOSAL_UPDATED,
        VkrProposalUpdatedData(proposal_id=proposal_id, status=status),
    )
