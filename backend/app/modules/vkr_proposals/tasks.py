"""Постановка в очередь и восстановление прогонов предложений."""

import asyncio
from uuid import UUID

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.broker import WorkerEvents, WorkerSessions, WorkerStorage, broker
from app.core.config import get_settings
from app.core.events import EventPublisher
from app.modules.agent.contract import RunAgent
from app.modules.agent.runner import run_agent
from app.modules.builds.tasks import WorkerCompiler
from app.modules.vkr_proposals import runner

logger = structlog.get_logger(__name__)
AGENT: RunAgent = run_agent


@broker.task(task_name="vkr.proposal")
async def run_proposal_job(
    proposal_id: UUID,
    sessionmaker: WorkerSessions,
    storage: WorkerStorage,
    events: WorkerEvents,
    compiler: WorkerCompiler,
) -> None:
    from app.modules.vkr_ai.tasks import wake_next

    user_id = await runner.execute(
        proposal_id,
        sessionmaker=sessionmaker,
        storage=storage,
        events=events,
        compiler=compiler,
        run_agent=AGENT,
        settings=get_settings(),
    )
    if user_id is not None:
        await wake_next(sessionmaker, user_id)


async def enqueue_proposal(proposal_id: UUID) -> None:
    await run_proposal_job.kiq(proposal_id)


async def watch_proposals(
    sessionmaker: async_sessionmaker[AsyncSession],
    events: EventPublisher,
) -> None:
    while True:
        try:
            await runner.sweep(sessionmaker, events, enqueue_proposal)
        except Exception as error:
            logger.warning("vkr_proposal_sweep_failed", error_type=type(error).__name__)
        await asyncio.sleep(30)
