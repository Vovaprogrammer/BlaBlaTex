"""Ссылки отправок на файлы хранилища."""

from collections.abc import Collection
from uuid import UUID

from sqlalchemy import select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.vkr_submissions.models import (
    Comparison,
    ComparisonPdfJob,
    Submission,
    SubmissionFile,
    SubmissionPdf,
)

_references = union_all(
    select(SubmissionFile.submission_id, SubmissionFile.blob_sha256.label("sha256")),
    select(SubmissionPdf.submission_id, SubmissionPdf.pdf_sha256),
    select(SubmissionPdf.submission_id, SubmissionPdf.synctex_sha256),
    select(Comparison.from_submission_id, ComparisonPdfJob.pdf_sha256).join(
        ComparisonPdfJob, ComparisonPdfJob.comparison_id == Comparison.id
    ),
).subquery()


async def referenced_blobs(session: AsyncSession, wanted: Collection[str]) -> set[str]:
    return set(
        await session.scalars(
            select(_references.c.sha256).where(_references.c.sha256.in_(wanted)).distinct()
        )
    )


async def project_blobs(session: AsyncSession, project_ids: Collection[UUID]) -> set[str]:
    return set(
        await session.scalars(
            select(_references.c.sha256)
            .join(Submission, Submission.id == _references.c.submission_id)
            .where(Submission.project_id.in_(project_ids), _references.c.sha256.is_not(None))
            .distinct()
        )
    )
