"""HTTP-интерфейс импорта для владельца ВКР."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, Form, UploadFile

from app.core.errors import not_implemented
from app.modules.projects.dependencies import OwnedProject
from app.modules.vkr_imports.schemas import (
    VkrImportApplied,
    VkrImportApplyRequest,
    VkrImportDetail,
    VkrImportInfo,
    VkrImportPreview,
    VkrImportPreviewRequest,
    VkrImportText,
)

router = APIRouter(prefix="/projects/{pid}/vkr/imports", tags=["vkr"])


@router.post("/docx", status_code=202)
async def upload_vkr_docx(
    project: OwnedProject, file: Annotated[UploadFile, File()], request_id: Annotated[UUID, Form()]
) -> VkrImportInfo:
    """Поставить документ Word в очередь импорта."""
    raise not_implemented()


@router.post("/text", status_code=201)
async def paste_vkr_text(project: OwnedProject, data: VkrImportText) -> VkrImportInfo:
    """Подготовить черновик из обычного текста."""
    raise not_implemented()


@router.get("/{import_id}")
async def get_vkr_import(project: OwnedProject, import_id: UUID) -> VkrImportDetail:
    """Получить состояние импорта и отчёт о переносе."""
    raise not_implemented()


@router.post("/{import_id}/previews", status_code=201)
async def preview_vkr_import(
    project: OwnedProject, import_id: UUID, data: VkrImportPreviewRequest
) -> VkrImportPreview:
    """Подготовить правки для выбранного режима и исходной редакции."""
    raise not_implemented()


@router.put("/{import_id}/apply")
async def apply_vkr_import(
    project: OwnedProject, import_id: UUID, data: VkrImportApplyRequest
) -> VkrImportApplied:
    """Применить подтверждённый предпросмотр одной записью истории."""
    raise not_implemented()
