"""Одна очередь по времени поступления для всех проектов инициатора."""

from typing import NamedTuple
from uuid import UUID

from sqlalchemy import literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth import service as auth
from app.modules.vkr_ai.models import Job
from app.modules.vkr_proposals import queue as proposals


class Entry(NamedTuple):
    id: UUID
    proposal: bool
    running: bool


async def pending(session: AsyncSession, user_id: UUID) -> list[Entry]:
    proposals_query = await proposals.active(session, user_id)
    active = (
        proposals_query.add_columns(literal(True).label("proposal"))
        .union_all(
            select(Job.id, Job.created_at, Job.status, literal(False)).where(
                Job.user_id == user_id, Job.status.in_(("queued", "running"))
            )
        )
        .subquery()
    )
    rows = await session.execute(select(active).order_by(active.c.created_at, active.c.id))
    return [Entry(row.id, row.proposal, row.status == "running") for row in rows]


async def positions(session: AsyncSession, user_id: UUID) -> dict[UUID, int]:
    waiting = (job.id for job in await pending(session, user_id) if not job.running)
    return {key: position for position, key in enumerate(waiting, 1)}


async def can_start(session: AsyncSession, user_id: UUID, job_id: UUID) -> bool:
    # Блокировку держим до перевода задания в running в той же транзакции.
    if not await auth.lock_user_quota_claim(session, user_id):
        return False
    jobs = await pending(session, user_id)
    return bool(jobs) and jobs[0].id == job_id and not any(job.running for job in jobs)
