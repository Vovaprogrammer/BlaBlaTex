"""Прогон предложения в воркере без записей в файлы и чат проекта."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID

import structlog
from pydantic import SecretStr
from sqlalchemy import Update, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import undefer

from app.core.config import Settings
from app.core.errors import AppError
from app.core.events import EventPublisher
from app.core.storage import Storage
from app.modules.agent.contract import HistoryMessage, RunAgent, RunRequest, RunResult
from app.modules.builds.compiler import CompilerClient
from app.modules.llm import service as llm
from app.modules.projects import service as projects
from app.modules.projects.service_tools import ServiceProjectTools
from app.modules.projects.tools import ToolContext
from app.modules.templates.registry import Registry
from app.modules.vkr_outline.search import find_section
from app.modules.vkr_proposals import references, service
from app.modules.vkr_proposals.models import Proposal
from app.modules.vkr_proposals.schemas import VkrProposalBuild, VkrProposalHunk
from app.modules.vkr_proposals.snapshot import Snapshot, diff_files
from app.modules.vkr_proposals.tools import ProposalTools

logger = structlog.get_logger(__name__)

RUN_TIMEOUT_S = 20 * 60
INTERRUPTED_MESSAGE = "Прогон предложения прерван. Запустите его ещё раз."
FAILED_MESSAGE = "Не удалось подготовить предложение. Попробуйте ещё раз."


class _SilentRunEvents:
    """Текст и вызовы инструментов черновика не идут в общий поток проекта."""

    async def delta(self, text: str) -> None:
        return None

    async def tool_call(self, call_id: str, tool: str, summary: str) -> None:
        return None

    async def tool_result(self, call_id: str, ok: bool, summary: str) -> None:
        return None


async def execute(
    proposal_id: UUID,
    *,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: Storage,
    events: EventPublisher,
    templates: Registry,
    compiler: CompilerClient,
    run_agent: RunAgent,
    settings: Settings,
) -> None:
    async with sessionmaker() as session:
        claimed = await session.scalar(
            select(Proposal)
            .where(Proposal.id == proposal_id, Proposal.status == "queued")
            .options(undefer(Proposal.snapshot), undefer(Proposal.request_text))
            .with_for_update()
        )
        if claimed is None:
            return
        project = await projects.get_project(session, claimed.project_id)
        if project is None:
            return
        owner_id = project.owner_id
        claimed.status = "running"
        claimed.started_at = datetime.now(UTC)
        await session.commit()
    await service.publish(events, claimed.project_id, proposal_id, "running")

    context = ToolContext(
        project_id=claimed.project_id, user_id=owner_id, actor="ai", changeset_id=None
    )
    user_key: SecretStr | None = None
    outcome: RunResult | None = None
    build: VkrProposalBuild | None = None
    hunks: list[VkrProposalHunk] = []
    remaining: Snapshot | None = None
    preview: bytes | None = None
    error_message: str | None = None
    cancel = asyncio.Event()
    try:
        async with asyncio.timeout(RUN_TIMEOUT_S):
            async with sessionmaker() as session:
                await llm.ensure_quota(session, owner_id, settings)
                user_key = await llm.usable_key(session, owner_id, settings)
            snapshot = Snapshot.model_validate(claimed.snapshot)
            tools = ProposalTools(
                proposal_id,
                snapshot,
                ServiceProjectTools(
                    context,
                    sessionmaker=sessionmaker,
                    storage=storage,
                    events=events,
                    templates=templates,
                    compiler=compiler,
                ),
                storage,
                compiler,
            )
            request = RunRequest(
                run_id=proposal_id,
                context=context,
                tools=tools,
                events=_SilentRunEvents(),
                history=[await _instruction(tools, claimed.section_id, claimed.request_text or "")],
                cancel=cancel,
                max_tokens=settings.agent_run_max_tokens,
                user_key=user_key,
            )
            outcome = await run_agent(request)
            if outcome.status == "done":
                compiled = await tools.compile()
                preview = tools.preview
                build = VkrProposalBuild(
                    status=compiled.status,
                    pages=compiled.pages,
                    errors=compiled.errors,
                    has_pdf=preview is not None,
                )
                hunks = await asyncio.to_thread(diff_files, snapshot.files, tools.files)
                remaining = snapshot.model_copy(
                    update={
                        "files": {
                            hunk.path: snapshot.files[hunk.path]
                            for hunk in hunks
                            if hunk.path in snapshot.files
                        },
                    }
                )
            else:
                error_message = outcome.error or FAILED_MESSAGE
    except AppError as error:
        error_message = error.message
    except TimeoutError:
        cancel.set()
        error_message = INTERRUPTED_MESSAGE
    except asyncio.CancelledError:
        cancel.set()
        await asyncio.shield(_interrupt(sessionmaker, events, proposal_id, claimed.project_id))
        raise
    except Exception as error:
        logger.warning(
            "vkr_proposal_failed", proposal_id=str(proposal_id), error_type=type(error).__name__
        )
        error_message = FAILED_MESSAGE

    async with sessionmaker() as session:
        row = await session.scalar(
            select(Proposal)
            .where(Proposal.id == proposal_id, Proposal.status == "running")
            .with_for_update()
        )
        if row is None:
            return
        if outcome is not None and user_key is None:
            usage = outcome.usage
            await llm.record_usage(
                session, owner_id, proposal_id, usage.tokens_in, usage.tokens_out, usage.cost
            )
        row.status = "done" if error_message is None else "failed"
        row.finished_at = datetime.now(UTC)
        row.request_text = None
        row.snapshot = remaining.model_dump(mode="json") if remaining is not None else None
        row.summary = outcome.text if outcome is not None else ""
        row.error = error_message
        row.build = build.model_dump(mode="json") if build is not None else None
        row.hunks = [hunk.model_dump(mode="json") for hunk in hunks]
        row.preview = preview
        await references.release_blobs(session, [proposal_id])
        await session.commit()
    await service.publish(events, claimed.project_id, proposal_id, row.status)


async def _instruction(tools: ProposalTools, section_id: str | None, text: str) -> HistoryMessage:
    subject = ""
    if section_id is not None:
        outline = await tools.get_vkr_outline()
        section = find_section(outline, section_id)
        ranges = ", ".join(
            f"{item.path}:{item.start_line}–{item.end_line}" for item in section.ranges[:20]
        )
        subject = f"Выбран раздел «{section.title}» ({ranges}).\n"
    return HistoryMessage(
        role="user",
        text=(
            "Подготовь предложение по ВКР. Инструменты меняют только черновой снимок. "
            "Проверь правки сборкой и кратко опиши результат и пробелы в исходных данных.\n"
            f"{subject}\nЗапрос студента:\n{text}"
        ),
    )


async def _interrupt(
    sessionmaker: async_sessionmaker[AsyncSession],
    events: EventPublisher,
    proposal_id: UUID,
    project_id: UUID,
) -> None:
    async with sessionmaker() as session:
        closed = await session.scalar(
            _fail_running().where(Proposal.id == proposal_id).returning(Proposal.id)
        )
        if closed is not None:
            await references.release_blobs(session, [closed])
        await session.commit()
    if closed is not None:
        await service.publish(events, project_id, proposal_id, "failed")


async def sweep(
    sessionmaker: async_sessionmaker[AsyncSession], events: EventPublisher, enqueue: service.Enqueue
) -> None:
    # Живой воркер сам завершает прогон по тому же пределу. После падения его подбирает обход.
    async with sessionmaker() as session:
        closed = (
            await session.execute(
                _fail_running()
                .where(Proposal.started_at < func.now() - timedelta(seconds=RUN_TIMEOUT_S + 30))
                .returning(Proposal.id, Proposal.project_id)
            )
        ).all()
        lost = (
            await session.scalars(
                select(Proposal.id)
                .where(
                    Proposal.status == "queued",
                    Proposal.created_at < func.now() - timedelta(seconds=30),
                )
                .order_by(Proposal.created_at)
            )
        ).all()
        await references.release_blobs(session, [proposal_id for proposal_id, _ in closed])
        await session.commit()
    for proposal_id, project_id in closed:
        await service.publish(events, project_id, proposal_id, "failed")
    for proposal_id in lost:
        await enqueue(proposal_id)


def _fail_running() -> Update:
    return (
        update(Proposal)
        .where(Proposal.status == "running")
        .values(
            status="failed",
            finished_at=func.now(),
            error=INTERRUPTED_MESSAGE,
            request_text=None,
            snapshot=None,
        )
    )
