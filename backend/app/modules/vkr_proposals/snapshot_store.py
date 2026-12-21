"""Снимок разбит по файлам: один объект JSONB ограничен в PostgreSQL."""

from collections.abc import Collection, Mapping
from itertools import batched
from uuid import UUID

from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.vkr_proposals.models import ProposalSnapshotFile
from app.modules.vkr_proposals.snapshot import SnapshotFile

# Небольшие пачки удерживают объём одного запроса независимо от размера всего проекта.
FILE_INSERT_BATCH = 32


async def save(session: AsyncSession, proposal_id: UUID, files: Mapping[str, SnapshotFile]) -> None:
    for batch in batched(files.items(), FILE_INSERT_BATCH):
        await session.execute(
            insert(ProposalSnapshotFile),
            [
                {"proposal_id": proposal_id, "path": path, "data": file.model_dump(mode="json")}
                for path, file in batch
            ],
        )


async def load(session: AsyncSession, proposal_id: UUID) -> dict[str, SnapshotFile]:
    rows = await session.execute(
        select(ProposalSnapshotFile.path, ProposalSnapshotFile.data).where(
            ProposalSnapshotFile.proposal_id == proposal_id
        )
    )
    return {path: SnapshotFile.model_validate(data) for path, data in rows}


async def get(session: AsyncSession, proposal_id: UUID, path: str) -> SnapshotFile | None:
    data = await session.scalar(
        select(ProposalSnapshotFile.data).where(
            ProposalSnapshotFile.proposal_id == proposal_id, ProposalSnapshotFile.path == path
        )
    )
    return SnapshotFile.model_validate(data) if data is not None else None


async def discard(
    session: AsyncSession, proposal_ids: Collection[UUID], *, keep_paths: Collection[str] = ()
) -> None:
    if proposal_ids:
        statement = delete(ProposalSnapshotFile).where(
            ProposalSnapshotFile.proposal_id.in_(proposal_ids)
        )
        if keep_paths:
            statement = statement.where(ProposalSnapshotFile.path.not_in(keep_paths))
        await session.execute(statement)
