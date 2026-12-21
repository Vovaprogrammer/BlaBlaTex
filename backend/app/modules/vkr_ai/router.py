"""Личные результаты ИИ по ВКР."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response

from app.core.db import DbSession
from app.core.events import ActivityEventsDep
from app.modules.auth.dependencies import BrowserUser
from app.modules.llm.dependencies import AppSettings
from app.modules.vkr_ai import service, tasks
from app.modules.vkr_ai.schemas import VkrAiJob, VkrAiRequest

router = APIRouter(prefix="/projects/{pid}/vkr/ai/jobs", tags=["vkr"])


def get_enqueue() -> service.Enqueue:
    return tasks.enqueue


@router.post("", responses={202: {"model": VkrAiJob}})
async def request_vkr_ai_job(
    pid: UUID,
    data: VkrAiRequest,
    user: BrowserUser,
    session: DbSession,
    settings: AppSettings,
    response: Response,
    events: ActivityEventsDep,
    enqueue: Annotated[service.Enqueue, Depends(get_enqueue)],
) -> VkrAiJob:
    """Запросить действие или получить готовый результат для той же редакции."""
    response.headers["Cache-Control"] = "private, no-store"
    job = await service.request(session, pid, user, data, settings, events, enqueue)
    if job.status != "done":
        response.status_code = 202
    return job


@router.get("/{job_id}")
async def get_vkr_ai_job(
    pid: UUID,
    job_id: UUID,
    user: BrowserUser,
    session: DbSession,
    response: Response,
) -> VkrAiJob:
    """Узнать место в очереди и результат своего запроса."""
    response.headers["Cache-Control"] = "private, no-store"
    return await service.get(session, pid, user, job_id)
