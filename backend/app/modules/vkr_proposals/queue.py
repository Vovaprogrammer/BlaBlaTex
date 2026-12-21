"""Предложения пользователя в общей очереди ВКР."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.events import VkrProposalStatus
from app.modules.projects import service as projects
from app.modules.vkr_proposals.models import Proposal


async def active(
    session: AsyncSession, user_id: UUID
) -> Select[tuple[UUID, datetime, VkrProposalStatus]]:
    project_ids = await projects.owner_project_ids(session, user_id)
    return select(Proposal.id, Proposal.created_at, Proposal.status).where(
        Proposal.project_id.in_(project_ids), Proposal.status.in_(("queued", "running"))
    )
