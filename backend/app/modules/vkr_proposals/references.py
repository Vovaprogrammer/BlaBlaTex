"""Ссылки на бинарные входы предложений для уборки хранилища."""

from collections.abc import Collection
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.vkr_proposals.models import Proposal, ProposalBlob


async def referenced_blobs(session: AsyncSession, wanted: Collection[str]) -> set[str]:
    rows = await session.scalars(
        select(ProposalBlob.sha256).where(ProposalBlob.sha256.in_(wanted)).distinct()
    )
    return set(rows)


async def project_blobs(session: AsyncSession, project_ids: Collection[UUID]) -> set[str]:
    rows = await session.scalars(
        select(ProposalBlob.sha256)
        .join(Proposal, Proposal.id == ProposalBlob.proposal_id)
        .where(Proposal.project_id.in_(project_ids))
        .distinct()
    )
    return set(rows)


async def release_blobs(session: AsyncSession, proposal_ids: Collection[UUID]) -> None:
    if proposal_ids:
        await session.execute(
            delete(ProposalBlob).where(ProposalBlob.proposal_id.in_(proposal_ids))
        )
