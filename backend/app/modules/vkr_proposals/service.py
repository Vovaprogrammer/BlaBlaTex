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
from app.modules.projects import service as projects
from app.modules.projects.models import Project
from app.modules.vkr_proposals.models import Proposal, ProposalBlob
from app.modules.vkr_proposals.schemas import (
    VkrProposal,
    VkrProposalBuild,
    VkrProposalCreate,
    VkrProposalHunk,
    VkrProposalInfo,
    VkrProposalList,
)
from app.modules.vkr_proposals.snapshot import MaterialContext, Snapshot, SnapshotFile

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
    snapshot = Snapshot(main=project.main_file, engine=project.engine, files=files)
    row = Proposal(
        project_id=project.id,
        base_revision=base_revision,
        request_text=text,
        section_id=data.section_id,
        status="queued",
        snapshot=snapshot.model_dump(mode="json"),
    )
    session.add(row)
    await session.flush()
    hashes = {file.sha256 for file in files.values() if file.sha256 is not None}
    session.add_all(ProposalBlob(proposal_id=row.id, sha256=sha256) for sha256 in hashes)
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
    return VkrProposalInfo.model_validate(row, from_attributes=True)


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
            query.order_by(Proposal.created_at.desc(), Proposal.id.desc()).limit(limit + 1)
        )
    ).all()
    page, has_more = split_page(rows, limit)
    return VkrProposalList(
        items=[VkrProposalInfo.model_validate(row, from_attributes=True) for row in page],
        has_more=has_more,
    )


async def details(session: AsyncSession, project: Project, proposal_id: UUID) -> VkrProposal:
    require_thesis(project)
    row = await session.scalar(
        select(Proposal)
        .where(Proposal.project_id == project.id, Proposal.id == proposal_id)
        .options(undefer(Proposal.hunks))
    )
    if row is None:
        raise not_found()
    info = VkrProposalInfo.model_validate(row, from_attributes=True)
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


async def publish(
    events: EventPublisher, project_id: UUID, proposal_id: UUID, status: VkrProposalStatus
) -> None:
    await events.publish(
        project_id,
        EventType.VKR_PROPOSAL_UPDATED,
        VkrProposalUpdatedData(proposal_id=proposal_id, status=status),
    )
