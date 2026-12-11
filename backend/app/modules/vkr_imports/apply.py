"""Предпросмотр и транзакция применения Word и вставленного текста в ВКР."""

import asyncio
import hashlib
import re
from collections import Counter
from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode, request_error
from app.core.storage import Storage
from app.modules.checks.report import outline_include_targets
from app.modules.projects import service as projects
from app.modules.projects.history import Writer
from app.modules.projects.models import File, Project
from app.modules.templates.meta import escape_latex
from app.modules.vkr_imports import service
from app.modules.vkr_imports.document import (
    CITATION_PLACEHOLDER,
    IMAGE_PLACEHOLDER,
    ImportedChapter,
    ImportedDocument,
    render,
)
from app.modules.vkr_imports.models import VkrImport, VkrImportImage
from app.modules.vkr_imports.paste import blocks_from_text
from app.modules.vkr_imports.schemas import (
    VkrImportApplied,
    VkrImportCitation,
    VkrImportFilePreview,
    VkrImportImagePreview,
    VkrImportInfo,
    VkrImportPreview,
    VkrImportPreviewRequest,
    VkrImportReport,
    VkrImportText,
)
from app.modules.vkr_outline import service as outline_service
from app.modules.vkr_outline.schemas import OutlineSection, SourceRange
from app.modules.vkr_proposals.schemas import VkrProposalHunk
from app.modules.vkr_proposals.snapshot import apply_hunk
from app.modules.vkr_sources import service as sources
from app.modules.vkr_sources.identifiers import DOI_PATTERN, normalize_doi, normalize_isbn
from app.modules.vkr_sources.schemas import VkrSourceOut

_IMAGE = re.compile(re.escape(IMAGE_PLACEHOLDER) + r"\{(image-\d{1,3}\.(?:png|jpg))\}")
_CITATION = re.compile(re.escape(CITATION_PLACEHOLDER) + r"\{(\d+)\}")
_DOI = re.compile(DOI_PATTERN, re.IGNORECASE)
_ISBN = re.compile(r"\bISBN(?:-1[03])?\s*:?\s*([0-9xX][0-9xX -]{8,24})", re.IGNORECASE)
_BIBLIOGRAPHY = re.compile(
    r"^\s*\\(?:chapter|section)\*?\{(?:список использованных источников|литература|"
    r"библиография|references)\}|^\s*\\(?:printbibliography|bibliography)\b",
    re.IGNORECASE,
)
_DOCUMENT_END = re.compile(r"^\s*\\end\{document\}\s*(?:%.*)?$")
_DOCUMENT_START = re.compile(r"^\s*\\begin\{document\}\s*(?:%.*)?$")
_TOC = re.compile(r"^\s*\\tableofcontents\b")
_DIRECT_INCLUDE = re.compile(r"^\s*\\(?:input|include)\{([^{}]+)\}\s*(?:%.*)?$")
_HEADING = re.compile(r"^\s*\\(?:chapter|section)\*?\{[^{}]*\}\s*(?:%.*)?$")


class StoredEdit(VkrImportFilePreview):
    base_file_id: UUID | None
    base: str | None

    def replay(self, current: str | None) -> str:
        patch = VkrProposalHunk(
            id=uuid4(),
            path=self.path,
            start_line=self.start_line,
            before=self.before,
            after=self.after,
            status="pending",
            changeset_id=None,
        )
        try:
            content = apply_hunk(patch, self.base, current)
        except AppError as error:
            if error.code == ErrorCode.PROPOSAL_CONFLICT:
                raise service.conflict(
                    "Исходный фрагмент изменился. Откройте новый предпросмотр."
                ) from None
            raise
        # Эти правки создают или меняют тексты. Они не удаляют файлы.
        assert content is not None
        return content

    def public(self) -> VkrImportFilePreview:
        return VkrImportFilePreview(
            path=self.path, start_line=self.start_line, before=self.before, after=self.after
        )


class StoredPreview(BaseModel):
    edits: list[StoredEdit]
    image_names: list[str]
    citations: list[VkrImportCitation]
    whole_revision: str | None = None
    attached_paths: set[str] = Field(default_factory=set)


async def paste(session: AsyncSession, project: Project, data: VkrImportText) -> VkrImportInfo:
    projects.require_vkr(project)
    if not data.text.strip():
        raise request_error(["body", "text"], "Вставьте непустой текст.")
    raw = data.text.encode()
    if len(raw) > projects.TEXT_FILE_MAX_BYTES:
        raise AppError(ErrorCode.PAYLOAD_TOO_LARGE, "Текст для вставки больше 2 МБ.", 413)
    digest = hashlib.sha256(b"text\0" + raw).hexdigest()
    project_id = project.id
    parsed = await asyncio.to_thread(lambda: render(blocks_from_text(data.text)))
    await projects.lock_snapshot_revision(session, project_id)
    row = await service.by_request(session, project_id, data.request_id, digest)
    if row is None:
        row = VkrImport(
            project_id=project_id,
            request_id=data.request_id,
            request_hash=digest,
            status="ready",
            expires_at=datetime.now(UTC) + service.RETENTION,
            document=parsed.document.model_dump(mode="json"),
            report=parsed.report.model_dump(mode="json"),
        )
        session.add(row)
        await session.flush()
    result = service.info(row)
    await session.commit()
    return result


def _matching_keys(record: str, library: list[VkrSourceOut]) -> set[str]:
    dois = {
        normalize_doi(candidate)
        for match in _DOI.finditer(record)
        for candidate in (match[0], match[0].rstrip(".,;:)]"))
    } - {None}
    isbns = {normalize_isbn(match[1]) for match in _ISBN.finditer(record)} - {None}
    return {
        source.cite_key
        for source in library
        if not source.needs_review and (source.record.doi in dois or source.record.isbn in isbns)
    }


def _resolved_citations(
    doc: ImportedDocument, data: VkrImportPreviewRequest, library: list[VkrSourceOut]
) -> list[VkrImportCitation]:
    keys = {source.cite_key for source in library}
    choices = {choice.number: choice.cite_key for choice in data.citations}
    numbers = doc.occurrences.keys() | doc.references.keys()
    if (
        len(choices) != len(data.citations)
        or choices.keys() - numbers
        or set(choices.values()) - keys
    ):
        raise request_error(["body", "citations"], "Выберите ссылки и ключи из этого проекта.")
    citations: list[VkrImportCitation] = []
    for number in sorted(numbers):
        refs = doc.references.get(number, [])
        candidates = _matching_keys(refs[0], library) if len(refs) == 1 else set()
        citation = VkrImportCitation(
            number=number,
            occurrences=doc.occurrences.get(number, 0),
            reference=refs[0] if refs else None,
            cite_key=None,
            state="unresolved",
        )
        if number in choices:
            citation.cite_key, citation.state = choices[number], "confirmed"
        elif len(candidates) == 1:
            citation.cite_key, citation.state = next(iter(candidates)), "matched"
        elif len(refs) > 1 or len(candidates) > 1:
            citation.state = "ambiguous"
        citations.append(citation)
    return citations


def _chapter(doc: ImportedDocument, chapter_id: str | None) -> ImportedChapter:
    for chapter in doc.chapters:
        if chapter.chapter_id == chapter_id or (chapter_id is None and len(doc.chapters) == 1):
            return chapter
    raise request_error(
        ["body", "source_chapter_id"], "Выберите главу в импортированном документе."
    )


def _lines(text: str) -> list[str]:
    chunks = text.split("\n")
    return [line + "\n" for line in chunks[:-1]] + ([chunks[-1]] if chunks[-1] else [])


def _edit(file: File, lines: list[str], start: int, end: int, after: str) -> StoredEdit:
    return StoredEdit(
        path=file.path,
        start_line=start + 1,
        before="".join(lines[start:end]),
        after=after,
        base_file_id=file.id,
        base=file.content,
    )


def _before_bibliography(lines: list[str]) -> int:
    index = next((index for index, line in enumerate(lines) if _BIBLIOGRAPHY.match(line)), None)
    if index is None:
        index = next((index for index, line in enumerate(lines) if _DOCUMENT_END.match(line)), None)
    if index is None:
        raise service.conflict("Не найден конец основного текста ВКР.")
    return index


def _start_body(lines: list[str], end: int, first: OutlineSection | None, main: str) -> int:
    # В основном шаблоне бланки, аннотация и содержание идут перед телом работы.
    for index, line in enumerate(lines[:end]):
        if _TOC.match(line):
            return index + 1
    if first is not None:
        if first.heading.path == main:
            return first.heading.start_line - 1
        for index, line in enumerate(lines[:end]):
            if match := _DIRECT_INCLUDE.match(line):
                path = match[1]
                if (path if path.endswith(".tex") else f"{path}.tex") == first.heading.path:
                    return index
        raise service.conflict("Не удалось определить начало основных глав ВКР.")
    # Пустой документ принимает импорт после команд оформления титульной части.
    if not any(_DOCUMENT_START.match(line) for line in lines[:end]):
        raise service.conflict("Не найдено начало документа ВКР.")
    return end


def _includes(
    main: File,
    outline: list[OutlineSection],
    chapters: list[ImportedChapter],
    directory: str,
    whole: bool,
) -> list[StoredEdit]:
    if main.content is None:
        raise service.conflict("Основной файл ВКР недоступен.")
    lines = _lines(main.content)
    end = _before_bibliography(lines)
    level = "chapter" if outline and outline[0].kind == "chapter" else "section"
    files: list[StoredEdit] = []
    includes: list[str] = []
    for index, chapter in enumerate(chapters, 1):
        path = f"{directory}/chapter-{index}.tex"
        title = escape_latex(chapter.title)
        body = chapter.content
        if level == "chapter":
            body = body.replace(r"\subsection{", r"\section{").replace(
                r"\subsubsection{", r"\subsection{"
            )
        files.append(
            StoredEdit(
                path=path,
                start_line=None,
                before=None,
                after=f"\\{level}{{{title}}}\n\n{body}\n",
                base_file_id=None,
                base=None,
            )
        )
        includes.append(f"\\input{{{path}}}\n")
    start = _start_body(lines, end, outline[0] if outline else None, main.path) if whole else end
    # Для вставки привязываемся к следующей строке, чтобы проверка различала точку вставки.
    replacement = "".join(includes)
    if start == end:
        replacement += lines[end]
        end += 1
    return [_edit(main, lines, start, end, replacement), *files]


def _chapter_body(section: OutlineSection, chapter: ImportedChapter) -> str:
    text = chapter.content
    if not text:
        raise request_error(["body", "source_chapter_id"], "В выбранной главе нет текста.")
    if section.kind == "chapter":
        return text.replace(r"\subsection{", r"\section{").replace(
            r"\subsubsection{", r"\subsection{"
        )
    return text


def _check_attached(outlines: outline_service.OutlineSources, paths: set[str]) -> None:
    if paths - outlines.files.keys():
        raise service.conflict("Исходная глава больше не подключена к работе.")
    counts: Counter[str] = Counter()
    for file in outlines.files.values():
        counts.update(target for target in outline_include_targets(file.content) if target in paths)
    if any(count > 1 for count in counts.values()):
        raise service.conflict("Глава использует файл, подключённый в нескольких местах.")


def _merged_ranges(
    file: File, ranges: list[SourceRange], lines: list[str]
) -> list[tuple[int, int]]:
    intervals: list[tuple[int, int]] = []
    for span in sorted(ranges, key=lambda span: span.start_line):
        start, end = span.start_line - 1, span.end_line
        if not 0 <= start < end <= len(lines) or file.version != span.version:
            raise service.conflict("Диапазон главы изменился.")
        if intervals and start < intervals[-1][1]:
            previous_start, previous_end = intervals[-1]
            # Карта включает физическую строку с \input в обе части, между которыми
            # развёрнут дочерний исходник. Прочие пересечения неоднозначны.
            if start != previous_end - 1 or not _DIRECT_INCLUDE.match(lines[start]):
                raise service.conflict("Диапазоны главы пересекаются в исходном файле.")
            intervals[-1] = (previous_start, max(previous_end, end))
        else:
            intervals.append((start, end))
    return intervals


def _append_chapter(file: File, section: OutlineSection, text: str) -> StoredEdit:
    if file.content is None or not section.ranges:
        raise service.conflict("Диапазон главы недоступен.")
    lines = _lines(file.content)
    last = section.ranges[-1]
    end = last.end_line
    if last.version != file.version or not 1 <= end <= len(lines):
        raise service.conflict("Диапазон главы изменился.")
    anchor = lines[end - 1].rstrip("\n")
    return _edit(file, lines, end - 1, end, f"{anchor}\n\n{text}\n")


def _replace_chapter_file(
    file: File,
    ranges: list[SourceRange],
    heading: SourceRange,
    text: str,
) -> StoredEdit:
    if file.content is None:
        raise service.conflict("Диапазон главы недоступен.")
    lines = _lines(file.content)
    intervals = _merged_ranges(file, ranges, lines)
    start, end = intervals[0][0], intervals[-1][1]
    if file.path == heading.path and (
        heading.start_line - 1 != start or not _HEADING.match(lines[start])
    ):
        raise service.conflict("Заголовок главы должен занимать отдельную строку.")
    output: list[str] = []
    previous_end = start
    for first, last in intervals:
        output.extend(lines[previous_end:first])
        for number in range(first, last):
            line = lines[number]
            if file.path == heading.path and number == start:
                output.append(f"{line.rstrip()}\n\n{text}\n")
            elif _DIRECT_INCLUDE.match(line):
                output.append(line)
            elif (r"\input" in line or r"\include" in line) and outline_include_targets(line):
                raise service.conflict("Подключение раздела должно занимать отдельную строку.")
        previous_end = last
    return _edit(file, lines, start, end, "".join(output))


async def _change_chapter(
    session: AsyncSession,
    project: Project,
    source_data: outline_service.OutlineSources,
    section: OutlineSection,
    roots: list[OutlineSection],
    chapter: ImportedChapter,
    replace: bool,
) -> tuple[list[StoredEdit], set[str]]:
    text = _chapter_body(section, chapter)
    ranges: dict[str, list[SourceRange]] = {}
    selected = section.ranges if replace else [section.ranges[-1]]
    for span in selected:
        ranges.setdefault(span.path, []).append(span)
    paths = set(ranges)
    await asyncio.to_thread(_check_attached, source_data, paths)
    for root in roots:
        if root.section_id == section.section_id:
            continue
        if any(
            span.start_line <= target.end_line and target.start_line <= span.end_line
            for span in root.ranges
            for target in ranges.get(span.path, ())
        ):
            raise service.conflict("Главы пересекаются в исходном файле.")
    edits: list[StoredEdit] = []
    for path, spans in ranges.items():
        file = await projects.read_file(session, project.id, path)
        if replace:
            edit = _replace_chapter_file(file, spans, section.heading, text)
        else:
            edit = _append_chapter(file, section, text)
        edits.append(edit)
    return edits, paths


async def _images(session: AsyncSession, import_id: UUID) -> dict[str, VkrImportImage]:
    rows = await session.scalars(
        select(VkrImportImage)
        .where(VkrImportImage.import_id == import_id)
        .order_by(VkrImportImage.name)
    )
    return {image.name: image for image in rows}


async def preview(
    session: AsyncSession, project: Project, import_id: UUID, data: VkrImportPreviewRequest
) -> VkrImportPreview:
    await projects.lock_snapshot_revision(session, project.id)
    row = await service.get_row(session, project, import_id, lock=True, draft=True)
    if row.status != "ready" or row.document is None:
        raise service.conflict("Импорт пока не готов к предпросмотру.")
    doc = ImportedDocument.model_validate(row.document)
    source_data = await outline_service.load_sources(session, project)
    outline = await asyncio.to_thread(source_data.index)
    targeted = data.mode in {"append_chapter", "replace_chapter"}
    if targeted != (data.section_id is not None) or targeted != (data.source_revision is not None):
        raise request_error(["body", "section_id"], "Выберите главу и редакцию для этого режима.")
    if targeted and (outline.source_revision != data.source_revision or outline.incomplete):
        raise service.conflict("Редакция оглавления изменилась. Обновите карту работы.")
    if data.title is not None and data.mode != "new_chapter":
        raise request_error(["body", "title"], "Название задаётся только для новой главы.")
    whole = data.mode == "whole_thesis"
    if whole and data.source_chapter_id is not None:
        raise request_error(
            ["body", "source_chapter_id"], "При импорте работы переносятся все главы."
        )
    chapters = doc.chapters if whole else [_chapter(doc, data.source_chapter_id)]
    if not chapters:
        raise service.conflict("В импорте нет глав.")
    if data.title is not None:
        chapters = [chapters[0].model_copy(update={"title": data.title})]

    citations = _resolved_citations(doc, data, (await sources.list_sources(session, project)).items)
    keys = {citation.number: citation.cite_key for citation in citations}
    directory = f"sections/imports/{import_id.hex}"
    image_names: set[str] = set()

    def image_path(match: re.Match[str]) -> str:
        image_names.add(match[1])
        return f"{directory}/{match[1]}"

    def citation_text(match: re.Match[str]) -> str:
        key = keys.get(int(match[1]))
        return f"\\cite{{{key}}}" if key else f"[{match[1]}]"

    prepared = [
        chapter.model_copy(
            update={
                "content": _IMAGE.sub(image_path, _CITATION.sub(citation_text, chapter.content))
            }
        )
        for chapter in chapters
    ]
    attached_paths: set[str] = set()
    if targeted:
        section = next(
            (section for section in outline.sections if section.section_id == data.section_id), None
        )
        if section is None or not section.ranges:
            raise request_error(["body", "section_id"], "Выберите главу верхнего уровня ВКР.")
        replace = data.mode == "replace_chapter"
        edits, attached_paths = await _change_chapter(
            session, project, source_data, section, outline.sections, prepared[0], replace
        )
    else:
        main = await projects.read_file(session, project.id, project.main_file)
        edits = _includes(main, outline.sections, prepared, directory, whole)
    images = await _images(session, import_id)
    if image_names - images.keys():
        raise service.conflict("Изображения импорта недоступны.")
    stored = StoredPreview(
        edits=edits,
        image_names=sorted(image_names),
        citations=citations,
        whole_revision=outline.source_revision if whole else None,
        attached_paths=attached_paths,
    )
    row.preview_id = uuid4()
    row.preview = stored.model_dump(mode="json")
    response = VkrImportPreview(
        preview_id=row.preview_id,
        files=[edit.public() for edit in edits],
        images=[_image_preview(directory, images[name]) for name in stored.image_names],
        citations=citations,
    )
    await session.commit()
    return response


def _image_preview(directory: str, image: VkrImportImage) -> VkrImportImagePreview:
    return VkrImportImagePreview(
        path=f"{directory}/{image.name}",
        mime="image/png" if image.mime == "image/png" else "image/jpeg",
        size=image.size,
    )


async def apply(
    session: AsyncSession,
    project: Project,
    import_id: UUID,
    preview_id: UUID,
    writer: Writer,
    storage: Storage,
) -> VkrImportApplied:
    await projects.lock_snapshot_revision(session, project.id)
    row = await service.get_row(session, project, import_id, lock=True, draft=True)
    if row.preview_id != preview_id:
        raise service.conflict("Подтвердите последний предпросмотр импорта.")
    if row.status == "applied" and row.changeset_id is not None:
        return VkrImportApplied(changeset_id=row.changeset_id)
    if row.status != "ready" or row.preview is None:
        raise service.conflict("Предпросмотр больше недоступен.")
    stored = StoredPreview.model_validate(row.preview)
    outlines = await outline_service.load_sources(session, project)
    if stored.whole_revision is not None and stored.whole_revision != outlines.revision:
        raise service.conflict("Исходный текст работы изменился. Откройте новый предпросмотр.")
    if stored.attached_paths:
        await asyncio.to_thread(_check_attached, outlines, stored.attached_paths)
    keys = {item.cite_key for item in stored.citations if item.cite_key}
    if keys:
        available = {item.cite_key for item in (await sources.list_sources(session, project)).items}
        if keys - available:
            raise service.conflict("Источник исчез из библиотеки. Откройте новый предпросмотр.")
    images = await _images(session, import_id)
    if set(stored.image_names) - images.keys():
        raise service.conflict("Изображения импорта недоступны.")
    directory = f"sections/imports/{import_id.hex}"
    binaries = [
        projects.ImportImage(f"{directory}/{image.name}", image.mime, image.sha256, image.size)
        for name in stored.image_names
        if (image := images.get(name)) is not None
    ]
    texts = [
        projects.ImportText(edit.path, edit.base_file_id, edit.replay) for edit in stored.edits
    ]
    async with session.begin_nested():
        changeset_id, change = await projects.apply_import_files(
            session, writer, project.id, texts, binaries, storage
        )
        report = VkrImportReport.model_validate(row.report)
        report.citations = stored.citations
        row.report = report.model_dump(mode="json")
        row.changeset_id = changeset_id
        row.status = "applied"
        row.expires_at = None
        row.document = row.preview = None
        await session.execute(delete(VkrImportImage).where(VkrImportImage.import_id == import_id))
    await session.commit()
    await change.publish()
    return VkrImportApplied(changeset_id=changeset_id)
