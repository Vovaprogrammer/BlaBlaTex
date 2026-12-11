"""Временные ссылки импорта на оригинальный DOCX и полученные из него изображения."""

from collections.abc import Collection
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.vkr_imports.models import VkrImport, VkrImportImage


async def referenced_blobs(session: AsyncSession, wanted: Collection[str]) -> set[str]:
    rows = await session.scalars(
        select(VkrImport.input_sha256)
        .where(VkrImport.input_sha256.in_(wanted))
        .union(select(VkrImportImage.sha256).where(VkrImportImage.sha256.in_(wanted)))
    )
    return {sha256 for sha256 in rows if sha256 is not None}


async def project_blobs(session: AsyncSession, project_ids: Collection[UUID]) -> set[str]:
    rows = await session.scalars(
        select(VkrImport.input_sha256)
        .where(VkrImport.project_id.in_(project_ids))
        .union(
            select(VkrImportImage.sha256)
            .join(VkrImport, VkrImport.id == VkrImportImage.import_id)
            .where(VkrImport.project_id.in_(project_ids))
        )
    )
    return {sha256 for sha256 in rows if sha256 is not None}
