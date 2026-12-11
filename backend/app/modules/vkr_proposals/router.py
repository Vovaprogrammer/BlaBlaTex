"""HTTP-интерфейс черновых предложений ВКР для владельца проекта."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Response

from app.core.errors import not_implemented
from app.modules.projects.dependencies import BrowserOwnedProject
from app.modules.vkr_proposals.schemas import (
    VkrProposal,
    VkrProposalCreate,
    VkrProposalHunk,
    VkrProposalHunkDecision,
    VkrProposalInfo,
    VkrProposalList,
)

router = APIRouter(prefix="/projects/{pid}/vkr/proposals", tags=["vkr"])


@router.post("", status_code=202)
async def create_vkr_proposal(
    project: BrowserOwnedProject, data: VkrProposalCreate
) -> VkrProposalInfo:
    """Сохранить базовую редакцию и поставить предложение в очередь."""
    raise not_implemented()


@router.get("")
async def list_vkr_proposals(
    project: BrowserOwnedProject,
    before: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> VkrProposalList:
    """Предложения проекта, новые первыми."""
    raise not_implemented()


@router.get("/{proposal_id}")
async def get_vkr_proposal(project: BrowserOwnedProject, proposal_id: UUID) -> VkrProposal:
    """Отчёт, состояние черновой сборки и фрагменты предложения."""
    raise not_implemented()


@router.get(
    "/{proposal_id}/preview",
    response_class=Response,
    responses={
        200: {"content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}}}
    },
)
async def get_vkr_proposal_preview(project: BrowserOwnedProject, proposal_id: UUID) -> Response:
    """PDF черновой сборки, если он получен."""
    raise not_implemented()


@router.put("/{proposal_id}/hunks/{hunk_id}")
async def decide_vkr_proposal_hunk(
    project: BrowserOwnedProject,
    proposal_id: UUID,
    hunk_id: UUID,
    data: VkrProposalHunkDecision,
) -> VkrProposalHunk:
    """Принять или отклонить один фрагмент предложения."""
    raise not_implemented()
