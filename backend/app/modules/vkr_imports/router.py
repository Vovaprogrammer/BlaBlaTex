"""HTTP-интерфейс импорта для владельца ВКР."""

from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.routing import APIRoute
from starlette.types import Message

from app.core.db import DbSession
from app.core.storage import StorageDep
from app.modules.projects.dependencies import OwnedProject, UserWriter
from app.modules.projects.service import MB, UPLOAD_FILE_MAX_BYTES
from app.modules.vkr_imports import apply, service, tasks
from app.modules.vkr_imports.schemas import (
    VkrImportApplied,
    VkrImportApplyRequest,
    VkrImportDetail,
    VkrImportInfo,
    VkrImportPreview,
    VkrImportPreviewRequest,
    VkrImportText,
)


class BoundedBodyRoute(APIRoute):
    """Ограничивает тело до разбора формы, в том числе запрос без Content-Length."""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def route(request: Request) -> Response:
            size = 0

            async def receive() -> Message:
                nonlocal size
                message = await request.receive()
                size += len(message.get("body", b""))
                if size > UPLOAD_FILE_MAX_BYTES + MB:
                    raise HTTPException(status_code=413)
                return message

            return await handler(Request(request.scope, receive=receive))

        return route


router = APIRouter(prefix="/projects/{pid}/vkr/imports", tags=["vkr"], route_class=BoundedBodyRoute)


def get_enqueue_import() -> service.Enqueue:
    """Задание очереди подменяется в тестах."""
    return tasks.enqueue_import


@router.post("/docx", status_code=202)
async def upload_vkr_docx(
    project: OwnedProject,
    file: Annotated[UploadFile, File()],
    request_id: Annotated[UUID, Form()],
    session: DbSession,
    storage: StorageDep,
    enqueue: Annotated[service.Enqueue, Depends(get_enqueue_import)],
) -> VkrImportInfo:
    """Поставить документ Word в очередь импорта."""
    return await service.submit_docx(
        session,
        project,
        request_id,
        await file.read(UPLOAD_FILE_MAX_BYTES + 1),
        file.filename or "",
        storage,
        enqueue,
    )


@router.post("/text", status_code=201)
async def paste_vkr_text(
    project: OwnedProject, data: VkrImportText, session: DbSession
) -> VkrImportInfo:
    """Подготовить черновик из обычного текста."""
    return await apply.paste(session, project, data)


@router.get("/{import_id}")
async def get_vkr_import(
    project: OwnedProject, import_id: UUID, session: DbSession
) -> VkrImportDetail:
    """Получить состояние импорта и отчёт о переносе."""
    return await service.get_detail(session, project, import_id)


@router.post("/{import_id}/previews", status_code=201)
async def preview_vkr_import(
    project: OwnedProject, import_id: UUID, data: VkrImportPreviewRequest, session: DbSession
) -> VkrImportPreview:
    """Подготовить правки для выбранного режима и исходной редакции."""
    return await apply.preview(session, project, import_id, data)


@router.put("/{import_id}/apply")
async def apply_vkr_import(
    project: OwnedProject,
    import_id: UUID,
    data: VkrImportApplyRequest,
    session: DbSession,
    writer: UserWriter,
    storage: StorageDep,
) -> VkrImportApplied:
    """Применить подтверждённый предпросмотр одной записью истории."""
    return await apply.apply(session, project, import_id, data.preview_id, writer, storage)
