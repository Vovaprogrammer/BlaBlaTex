"""HTTP-интерфейс кабинета руководителя и привязки ВКР."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Response

from app.core.db import DbSession
from app.core.errors import not_implemented
from app.modules.auth.dependencies import BrowserUser
from app.modules.llm.dependencies import AppSettings
from app.modules.projects.dependencies import BrowserOwnedProject
from app.modules.vkr_supervision import service
from app.modules.vkr_supervision.schemas import (
    SupervisedProjects,
    SupervisorCode,
    SupervisorConfirmation,
    SupervisorLink,
    SupervisorPreview,
    SupervisorPreviewRequest,
    SupervisorProfile,
    SupervisorSettings,
)

router = APIRouter(prefix="/supervision", tags=["vkr"])
project_router = APIRouter(prefix="/projects/{pid}/vkr/supervisor", tags=["vkr"])


@router.get("/profile")
async def get_supervisor_profile(
    user: BrowserUser, response: Response, session: DbSession, settings: AppSettings
) -> SupervisorSettings:
    """Прочитать профиль и текущий код руководителя."""
    response.headers["Cache-Control"] = "private, no-store"
    return await service.get_settings(session, user, settings)


@router.put("/profile")
async def save_supervisor_profile(
    user: BrowserUser, data: SupervisorProfile, session: DbSession
) -> SupervisorProfile:
    """Заполнить или обновить профиль руководителя."""
    return await service.save_profile(session, user, data)


@router.post("/code/rotate")
async def rotate_supervisor_code(
    user: BrowserUser, response: Response, session: DbSession, settings: AppSettings
) -> SupervisorCode:
    """Выдать новый код руководителя."""
    response.headers["Cache-Control"] = "private, no-store"
    return SupervisorCode(code=await service.rotate_code(session, user, settings))


@project_router.post("/preview")
async def preview_project_supervisor(
    project: BrowserOwnedProject, data: SupervisorPreviewRequest
) -> SupervisorPreview:
    """Посмотреть профиль по коду и получить подтверждение для проекта."""
    raise not_implemented()


@project_router.get("")
async def get_project_supervisor(project: BrowserOwnedProject) -> SupervisorLink | None:
    """Прочитать действующую связь проекта."""
    raise not_implemented()


@project_router.put("")
async def confirm_project_supervisor(
    project: BrowserOwnedProject, data: SupervisorConfirmation
) -> SupervisorLink:
    """Подтвердить привязку руководителя."""
    raise not_implemented()


@router.get("/projects")
async def list_supervised_projects(
    user: BrowserUser,
    before: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> SupervisedProjects:
    """Показать карточки работ, связанных с текущим руководителем."""
    raise not_implemented()


@project_router.delete("/{link_id}", status_code=204)
async def unlink_project_supervisor(project: BrowserOwnedProject, link_id: UUID) -> None:
    """Отвязать руководителя со стороны владельца."""
    raise not_implemented()


@router.delete("/links/{link_id}", status_code=204)
async def unlink_supervised_project(user: BrowserUser, link_id: UUID) -> None:
    """Отвязать работу со стороны руководителя."""
    raise not_implemented()
