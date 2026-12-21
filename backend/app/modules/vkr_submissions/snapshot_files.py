"""Чтение входов из неизменяемой отправки."""

from collections.abc import Collection
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.projects.paths import DEFENSE_PATHS
from app.modules.vkr_proposals.snapshot import SnapshotFile
from app.modules.vkr_submissions.models import SubmissionFile


async def thesis_files(
    session: AsyncSession, submission_id: UUID, paths: Collection[str] | None = None
) -> dict[str, SnapshotFile]:
    return await submitted_files(session, submission_id, paths, thesis_only=True)


async def submitted_files(
    session: AsyncSession,
    submission_id: UUID,
    paths: Collection[str] | None = None,
    *,
    thesis_only: bool = False,
    file_ids: Collection[UUID] | None = None,
) -> dict[str, SnapshotFile]:
    if paths is not None and not paths:
        return {}
    statement = select(SubmissionFile.path, SubmissionFile.data).where(
        SubmissionFile.submission_id == submission_id,
    )
    if file_ids is not None:
        if not file_ids:
            return {}
        statement = statement.where(
            SubmissionFile.data["file_id"].astext.in_([str(key) for key in file_ids])
        )
    if thesis_only:
        statement = statement.where(SubmissionFile.path.not_in(DEFENSE_PATHS))
    if paths is not None:
        statement = statement.where(SubmissionFile.path.in_(paths))
    rows = await session.execute(statement.order_by(SubmissionFile.path))
    return {path: SnapshotFile.model_validate(data) for path, data in rows}
