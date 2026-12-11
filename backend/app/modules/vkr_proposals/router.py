"""HTTP-интерфейс черновых предложений ВКР для владельца проекта."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response

from app.core.db import DbSession
from app.core.events import EventsDep
from app.modules.llm.dependencies import AppSettings
from app.modules.projects.dependencies import BrowserOwnedProject
from app.modules.templates.dependencies import Templates
from app.modules.vkr_proposals import service, tasks
from app.modules.vkr_proposals.schemas import (
    VkrProposal,
    VkrProposalCreate,
    VkrProposalHunk,
    VkrProposalHunkDecision,
    VkrProposalInfo,
    VkrProposalList,
)

router = APIRouter(prefix="/projects/{pid}/vkr/proposals", tags=["vkr"])


def get_enqueue_proposal() -> service.Enqueue:
    """Постановка фонового прогона, которую подменяют интеграционные тесты."""
    return tasks.enqueue_proposal


@router.post("", status_code=202)
async def create_vkr_proposal(
    project: BrowserOwnedProject,
    data: VkrProposalCreate,
    session: DbSession,
    settings: AppSettings,
    templates: Templates,
    enqueue: Annotated[service.Enqueue, Depends(get_enqueue_proposal)],
) -> VkrProposalInfo:
    """Сохранить базовую редакцию и поставить предложение в очередь."""
    return await service.create(session, project, data, settings, templates, enqueue)


@router.get("")
async def list_vkr_proposals(
    project: BrowserOwnedProject,
    session: DbSession,
    before: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> VkrProposalList:
    """Предложения проекта, новые первыми."""
    return await service.list_proposals(session, project, before, limit)


@router.get("/{proposal_id}")
async def get_vkr_proposal(
    project: BrowserOwnedProject, session: DbSession, proposal_id: UUID
) -> VkrProposal:
    """Отчёт, состояние черновой сборки и фрагменты предложения."""
    return await service.details(session, project, proposal_id)


@router.get(
    "/{proposal_id}/preview",
    response_class=Response,
    responses={
        200: {"content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}}}
    },
)
async def get_vkr_proposal_preview(
    project: BrowserOwnedProject, session: DbSession, proposal_id: UUID
) -> Response:
    """PDF черновой сборки, если он получен."""
    content = await service.preview(session, project, proposal_id)
    return Response(
        content, media_type="application/pdf", headers={"Cache-Control": "private, no-store"}
    )


@router.put("/{proposal_id}/hunks/{hunk_id}")
async def decide_vkr_proposal_hunk(
    project: BrowserOwnedProject,
    proposal_id: UUID,
    hunk_id: UUID,
    data: VkrProposalHunkDecision,
    session: DbSession,
    events: EventsDep,
) -> VkrProposalHunk:
    """Принять или отклонить один фрагмент предложения."""
    return await service.decide_hunk(session, project, proposal_id, hunk_id, data, events)
