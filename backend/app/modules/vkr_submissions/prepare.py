"""Проверка выбранных сборок и подготовка неизменяемого снимка."""

import asyncio
import hashlib
import re
from dataclasses import dataclass, replace
from uuid import UUID

from app.core.errors import AppError, ErrorCode, request_error
from app.core.storage import BlobNotFoundError, Storage
from app.modules.builds import service as builds
from app.modules.builds.log_parser import unwrap
from app.modules.builds.models import Build
from app.modules.builds.schemas import BuildError
from app.modules.checks.context import BuildOutcome, Snapshot
from app.modules.checks.engine import check_project
from app.modules.checks.schemas import CheckId
from app.modules.projects.models import File
from app.modules.projects.schemas import Engine
from app.modules.vkr_outline.index import (
    SourceFile,
    index_outline,
    is_outline_source,
    outline_revision,
)
from app.modules.vkr_outline.schemas import VkrOutline
from app.modules.vkr_proposals.snapshot import SnapshotFile
from app.modules.vkr_submissions.chapters import ChapterRevision, chapter_revisions
from app.modules.vkr_submissions.schemas import (
    SubmittedDocument,
    VkrSubmissionFinding,
    VkrSubmissionReport,
    VkrSubmissionRequest,
    VkrSubmittedChecks,
)

_UNRESOLVED = re.compile(
    r"^(?:LaTeX|Package [\w.-]+) Warning:\s*"
    r"(?:There were undefined (?:references|citations)\b|"
    r"(?:Reference|Citation)\s+.+?\bundefined\b)",
    re.IGNORECASE | re.MULTILINE,
)
_LOG_CHECKS = frozenset[CheckId]({"text-overflow", "missing-glyph"})


@dataclass(frozen=True)
class Document:
    kind: SubmittedDocument
    build: Build
    files: list[File]
    engine: Engine
    main: str


@dataclass(frozen=True)
class Prepared:
    files: dict[str, SnapshotFile]
    outline: VkrOutline
    report: VkrSubmissionReport
    chapters: dict[str, ChapterRevision]


def conflict(message: str, reason: str, *, build_id: UUID | None = None) -> AppError:
    details = {"reason": reason}
    if build_id is not None:
        details["build_id"] = str(build_id)
    return AppError(ErrorCode.SUBMISSION_CONFLICT, message, 409, details)


async def prepare(
    storage: Storage,
    data: VkrSubmissionRequest,
    documents: list[Document],
    snapshot: Snapshot,
    checks: list[CheckId],
) -> Prepared:
    logs = []
    for document in documents:
        build = document.build
        if build.status != "ok" or not build.pdf_sha256 or not build.log_sha256:
            raise conflict(
                "Сначала успешно соберите документ", "build_unavailable", build_id=build.id
            )
        try:
            logs.append(await storage.get(build.log_sha256))
        except BlobNotFoundError:
            raise conflict(
                "Лог сборки потерян. Соберите документ снова",
                "build_unavailable",
                build_id=build.id,
            ) from None
    return await asyncio.to_thread(_prepare, data, documents, logs, snapshot, checks)


def _prepare(
    data: VkrSubmissionRequest,
    documents: list[Document],
    logs: list[bytes],
    snapshot: Snapshot,
    checks: list[CheckId],
) -> Prepared:
    main = documents[0]
    source_files = {
        file.path: SourceFile(file.content, file.version)
        for file in main.files
        if file.role == "source"
        and file.content is not None
        and is_outline_source(file.path, main.main)
    }
    source_revision = outline_revision(
        main.main,
        {
            path: hashlib.sha256(file.content.encode()).hexdigest()
            for path, file in source_files.items()
        },
    )
    if main.build.vkr_source_revision != source_revision:
        raise _stale_build(main.build)
    reports = []
    files = {}
    for document, log in zip(documents, logs, strict=True):
        digest = builds.vkr_files_digest(
            document.files, engine=document.engine, main=document.main, document=document.kind
        )
        if document.build.vkr_inputs_digest != digest:
            raise _stale_build(document.build)
        findings = _findings(document, log, snapshot, checks)
        reports.append(
            VkrSubmittedChecks(
                document=document.kind, build_id=document.build.id, findings=findings
            )
        )
        for file in document.files:
            if file.path not in files:
                files[file.path] = SnapshotFile.from_file(file, True)
    outline = index_outline(main.main, source_files, snapshot_revision=source_revision)
    valid = {section.section_id for section in outline.sections}
    for index, section_id in enumerate(data.focus_section_ids):
        if section_id not in valid:
            raise request_error(
                ["body", "focus_section_ids", index],
                "Выберите главу отправляемой редакции без повторов",
            )
        valid.remove(section_id)
    return Prepared(
        files,
        outline,
        VkrSubmissionReport(source_revision=source_revision, documents=reports),
        chapter_revisions(outline, {file.path: files[file.path] for file in main.files}),
    )


def _stale_build(build: Build) -> AppError:
    return conflict("Документ изменился. Соберите его снова", "stale_build", build_id=build.id)


def _findings(
    document: Document, log: bytes, snapshot: Snapshot, checks: list[CheckId]
) -> list[VkrSubmissionFinding]:
    build = document.build
    # Проверяем весь финальный лог, включая сообщения за пределами лимита UI-диагностики.
    if _UNRESOLVED.search("\n".join(unwrap(log, document.engine))):
        raise conflict(
            "В сборке есть неразрешённые ссылки или цитаты",
            "unresolved_references",
            build_id=build.id,
        )
    diagnostics = [BuildError.model_validate(item) for item in build.errors]
    findings = [
        VkrSubmissionFinding(
            code="compiler",
            level=item.severity,
            message=item.message,
            file=item.file,
            line=item.line,
        )
        for item in diagnostics
    ]
    outcome = BuildOutcome(
        status="ok", errors=sum(item.severity == "error" for item in diagnostics), log=log
    )
    enabled = _LOG_CHECKS | set(checks)
    if document.kind == "slides":
        enabled = _LOG_CHECKS
        snapshot = replace(
            snapshot,
            main_file=document.main,
            engine=document.engine,
            texts={file.path: file.content for file in document.files if file.content is not None},
            files=frozenset(file.path for file in document.files),
        )
    findings.extend(
        VkrSubmissionFinding(
            code=item.check,
            level=item.level,
            message=item.message,
            file=item.file,
            line=item.line,
        )
        for item in check_project(snapshot, enabled, outcome)
    )
    return findings
