"""Записи проекта и согласованное обновление библиографии."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode, request_error
from app.core.events import EventPublisher
from app.modules.materials import service as materials
from app.modules.materials.models import MaterialText
from app.modules.projects import service as projects
from app.modules.projects.history import ProjectChange, Writer
from app.modules.projects.models import File, Project
from app.modules.templates.meta import LIBRARY_BIB_PATH, LIBRARY_META_HOOK
from app.modules.templates.registry import META_FILE
from app.modules.vkr_sources.bibtex import render_bibliography
from app.modules.vkr_sources.identifiers import (
    clean_text,
    compare_text,
    normalize_doi,
    normalize_isbn,
    normalize_url,
)
from app.modules.vkr_sources.models import VkrSource
from app.modules.vkr_sources.schemas import (
    VkrSourceCandidate,
    VkrSourceList,
    VkrSourceOut,
    VkrSourcePatch,
    VkrSourcePdf,
    VkrSourceRecord,
)

MAX_SOURCES = 500


def require_vkr(project: Project) -> None:
    if project.kind != "vkr":
        raise request_error(["path", "pid"], "Библиотека доступна только в проектах ВКР")


def normalize_record(record: VkrSourceRecord) -> VkrSourceRecord:
    """Проверяет идентификаторы и приводит библиографические поля к одному виду."""
    data = record.model_dump()
    for field in ("title", "publication", "publisher", "volume", "issue", "pages"):
        if isinstance(value := data[field], str):
            data[field] = clean_text(value) or None
    data["authors"] = [cleaned for author in record.authors if (cleaned := clean_text(author))]
    if data["title"] is None:
        raise request_error(["body", "record", "title"], "Укажите название источника")
    if record.doi is not None:
        data["doi"] = normalize_doi(record.doi)
        if data["doi"] is None:
            raise request_error(["body", "record", "doi"], "Укажите DOI в виде 10.…/…")
    if record.isbn is not None:
        data["isbn"] = normalize_isbn(record.isbn)
        if data["isbn"] is None:
            raise request_error(["body", "record", "isbn"], "Укажите действительный ISBN")
    if record.url is not None:
        url = normalize_url(record.url)
        if url is None or len(str(url)) > 2048:
            raise request_error(["body", "record", "url"], "Укажите адрес HTTP или HTTPS")
        data["url"] = str(url)
    return VkrSourceRecord.model_validate(data)


async def _rows(session: AsyncSession, project_id: UUID) -> list[VkrSource]:
    result = await session.scalars(
        select(VkrSource).where(VkrSource.project_id == project_id).order_by(VkrSource.position)
    )
    return list(result)


async def _source(session: AsyncSession, project_id: UUID, source_id: UUID) -> VkrSource:
    row = await session.scalar(
        select(VkrSource).where(VkrSource.project_id == project_id, VkrSource.id == source_id)
    )
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, "Источник не найден", 404)
    return row


def _is_pdf(file: File) -> bool:
    return file.kind == "binary" and file.role == "material" and file.mime == "application/pdf"


async def get_pdf(
    session: AsyncSession, project_id: UUID, path: str, *, lock_for_read: bool = False
) -> File:
    file = await projects.find_file(
        session, project_id, path, fresh=True, lock_for_read=lock_for_read
    )
    if file is None:
        raise AppError(ErrorCode.NOT_FOUND, "Файл источника не найден", 404)
    if not _is_pdf(file):
        raise request_error(["body", "pdf_path"], "Выберите PDF-файл из материалов проекта")
    return file


def _attachment(
    row: VkrSource, file: File | None, extracted: MaterialText | None
) -> VkrSourcePdf | None:
    if file is None:
        return None
    status = extracted.status if extracted is not None else "pending"
    return VkrSourcePdf(
        file_id=file.id,
        path=file.path,
        version=file.version,
        status="stale" if row.pdf_version != file.version else status,
    )


async def _outputs(
    session: AsyncSession, project_id: UUID, rows: Sequence[VkrSource]
) -> list[VkrSourceOut]:
    ids = {row.pdf_file_id for row in rows if row.pdf_file_id is not None}
    files = {
        file.id: file
        for file in await projects.find_material_files(session, project_id, ids)
        if _is_pdf(file)
    }
    extracted = await materials.statuses(session, files.keys())
    return [
        VkrSourceOut(
            id=row.id,
            cite_key=row.cite_key,
            method=row.method,
            external_id=row.external_id,
            needs_review=row.needs_review,
            record=VkrSourceRecord.model_validate(row.record),
            pdf=_attachment(row, files.get(row.pdf_file_id), extracted.get(row.pdf_file_id))
            if row.pdf_file_id is not None
            else None,
        )
        for row in rows
    ]


async def list_sources(session: AsyncSession, project: Project) -> VkrSourceList:
    require_vkr(project)
    return VkrSourceList(
        items=await _outputs(session, project.id, await _rows(session, project.id))
    )


async def get_source(session: AsyncSession, project: Project, source_id: UUID) -> VkrSourceOut:
    require_vkr(project)
    row = await _source(session, project.id, source_id)
    return (await _outputs(session, project.id, [row]))[0]


def _signature(record: VkrSourceRecord) -> tuple[object, ...]:
    return (
        record.kind,
        compare_text(record.title),
        tuple(compare_text(name) for name in record.authors),
        record.year,
        compare_text(record.publication or ""),
        compare_text(record.publisher or ""),
    )


def _duplicate(
    rows: Sequence[VkrSource],
    candidate: VkrSourceCandidate,
    pdf_id: UUID | None,
) -> VkrSource | None:
    record = candidate.record
    signature = _signature(record)
    for row in rows:
        other = VkrSourceRecord.model_validate(row.record)
        if (
            (pdf_id is not None and row.pdf_file_id == pdf_id)
            or (record.doi is not None and record.doi == other.doi)
            or (
                record.kind == other.kind == "book"
                and record.isbn is not None
                and record.isbn == other.isbn
                and not (record.doi and other.doi and record.doi != other.doi)
            )
            or (
                candidate.external_id is not None
                and candidate.method == row.method
                and candidate.external_id == row.external_id
            )
            or (
                record.kind == other.kind == "website"
                and record.url is not None
                and record.url == other.url
            )
        ):
            return row
        if (record.doi and other.doi and record.doi != other.doi) or (
            record.isbn and other.isbn and record.isbn != other.isbn
        ):
            continue
        if signature == _signature(other):
            return row
    return None


async def _install_library_hook(
    session: AsyncSession, writer: Writer, project_id: UUID
) -> ProjectChange | None:
    meta = await projects.find_file(session, project_id, META_FILE)
    if meta is None or meta.kind != "text" or meta.role != "generated":
        return None
    text = (await projects.read_text_file(session, project_id, META_FILE)).content or ""
    if LIBRARY_META_HOOK in text:
        return None
    # Обновляем сохранённый meta.tex проектов, созданных до библиотеки.
    return await projects.write_generated_file(
        session,
        writer,
        project_id,
        META_FILE,
        text.rstrip() + "\n" + LIBRARY_META_HOOK + "\n",
        enforce_project_limit=True,
    )


async def _save(
    session: AsyncSession,
    project: Project,
    events: EventPublisher,
    rows: Sequence[VkrSource],
) -> None:
    """Изменяет карточки и производный .bib в одной транзакции."""
    writer = Writer(events, "system", project.owner_id)
    try:
        await session.flush()
        content = render_bibliography(
            (row.cite_key, VkrSourceRecord.model_validate(row.record)) for row in rows
        )
        meta_change = await _install_library_hook(session, writer, project.id) if rows else None
        bib_change = await projects.write_generated_file(
            session,
            writer,
            project.id,
            LIBRARY_BIB_PATH,
            content,
            require_text=True,
            enforce_project_limit=True,
            preserve_source=True,
        )
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    for change in (meta_change, bib_change):
        if change is not None:
            await change.publish()


async def _start_write(session: AsyncSession, project: Project) -> list[VkrSource]:
    require_vkr(project)
    await projects.lock_project_for_metadata(session, project)
    return await _rows(session, project.id)


async def add_source(
    session: AsyncSession,
    project: Project,
    events: EventPublisher,
    candidate: VkrSourceCandidate,
    pdf_path: str | None,
    *,
    expected_pdf_version: int | None = None,
) -> VkrSourceOut:
    candidate = candidate.model_copy(update={"record": normalize_record(candidate.record)})
    rows = await _start_write(session, project)
    pdf = await get_pdf(session, project.id, pdf_path) if pdf_path is not None else None
    if pdf is not None and expected_pdf_version is not None and pdf.version != expected_pdf_version:
        raise AppError(
            ErrorCode.FILE_CONFLICT,
            "PDF изменился. Откройте запись заново",
            412,
            {"current_version": pdf.version},
        )
    duplicate = _duplicate(rows, candidate, pdf.id if pdf is not None else None)
    if duplicate is not None:
        if duplicate.pdf_file_id is None and pdf is not None:
            duplicate.pdf_file_id, duplicate.pdf_version = pdf.id, pdf.version
            await session.commit()
        return (await _outputs(session, project.id, [duplicate]))[0]
    if len(rows) >= MAX_SOURCES:
        raise AppError(
            ErrorCode.PAYLOAD_TOO_LARGE, "В библиотеке может быть до 500 источников", 413
        )
    row = VkrSource(
        project_id=project.id,
        method=candidate.method,
        external_id=candidate.external_id,
        needs_review=candidate.needs_review,
        record=candidate.record.model_dump(mode="json"),
        pdf_file_id=pdf.id if pdf is not None else None,
        pdf_version=pdf.version if pdf is not None else None,
    )
    session.add(row)
    await _save(session, project, events, [*rows, row])
    return (await _outputs(session, project.id, [row]))[0]


async def update_source(
    session: AsyncSession,
    project: Project,
    events: EventPublisher,
    source_id: UUID,
    data: VkrSourcePatch,
) -> VkrSourceOut:
    rows = await _start_write(session, project)
    row = next((row for row in rows if row.id == source_id), None)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, "Источник не найден", 404)
    pdf_file_id = row.pdf_file_id
    pdf_version = row.pdf_version
    if "pdf_path" in data.model_fields_set:
        pdf = (
            await get_pdf(session, project.id, data.pdf_path) if data.pdf_path is not None else None
        )
        pdf_file_id = pdf.id if pdf is not None else None
        pdf_version = pdf.version if pdf is not None else None
    current = VkrSourceRecord.model_validate(row.record)
    record = normalize_record(data.record) if data.record is not None else current
    candidate = VkrSourceCandidate(
        method=row.method, external_id=row.external_id, record=record, needs_review=True
    )
    if _duplicate([other for other in rows if other.id != row.id], candidate, pdf_file_id):
        raise AppError(ErrorCode.ALREADY_EXISTS, "Такой источник уже есть в библиотеке", 409)
    row.pdf_file_id, row.pdf_version = pdf_file_id, pdf_version
    if record != current:
        row.record, row.needs_review = record.model_dump(mode="json"), True
        await _save(session, project, events, rows)
    else:
        await session.commit()
    return (await _outputs(session, project.id, [row]))[0]


async def delete_source(
    session: AsyncSession,
    project: Project,
    events: EventPublisher,
    source_id: UUID,
) -> None:
    rows = await _start_write(session, project)
    row = next((row for row in rows if row.id == source_id), None)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, "Источник не найден", 404)
    await session.delete(row)
    await _save(session, project, events, [other for other in rows if other.id != source_id])
