"""Проверка выбранных сборок и подготовка неизменяемого снимка."""

import asyncio
import hashlib
from dataclasses import dataclass, replace
from uuid import UUID

from app.core.errors import AppError, ErrorCode, request_error
from app.core.storage import BlobNotFoundError, Storage
from app.modules.builds import service as builds
from app.modules.builds.compiler import CompilerClient
from app.modules.builds.models import Build
from app.modules.builds.schemas import BuildError
from app.modules.checks.context import BuildOutcome, Snapshot
from app.modules.checks.engine import Assessment, assess_project
from app.modules.checks.schemas import CheckFinding, CheckId
from app.modules.checks.vkr_log import unresolved_references
from app.modules.checks.vkr_pages import page_finding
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
    compiler: CompilerClient | None,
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
    prepared, assessment = await asyncio.to_thread(
        _prepare, data, documents, logs, snapshot, checks
    )
    if assessment is not None:
        build = documents[0].build
        page = await page_finding(storage, compiler, build, assessment)
        if page is not None:
            prepared.report.documents[0].findings.insert(
                len(build.errors), _submitted_finding(page)
            )
    return prepared


def _prepare(
    data: VkrSubmissionRequest,
    documents: list[Document],
    logs: list[bytes],
    snapshot: Snapshot,
    checks: list[CheckId],
) -> tuple[Prepared, Assessment | None]:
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
    main_assessment = None
    files = {}
    for document, log in zip(documents, logs, strict=True):
        digest = builds.vkr_files_digest(
            document.files, engine=document.engine, main=document.main, document=document.kind
        )
        if document.build.vkr_inputs_digest != digest:
            raise _stale_build(document.build)
        findings, assessment = _findings(document, log, snapshot, checks)
        if document.kind == "main":
            main_assessment = assessment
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
    ), main_assessment


def _stale_build(build: Build) -> AppError:
    return conflict("Документ изменился. Соберите его снова", "stale_build", build_id=build.id)


def _findings(
    document: Document, log: bytes, snapshot: Snapshot, checks: list[CheckId]
) -> tuple[list[VkrSubmissionFinding], Assessment]:
    build = document.build
    # Проверяем весь финальный лог, включая сообщения за пределами лимита UI-диагностики.
    if next(unresolved_references(log, document.engine), None) is not None:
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
            thesis=None,
            texts={file.path: file.content for file in document.files if file.content is not None},
            files=frozenset(file.path for file in document.files),
        )
    assessment = assess_project(snapshot, enabled, outcome)
    findings.extend(_submitted_finding(item) for item in assessment.findings)
    return findings, assessment


def _submitted_finding(item: CheckFinding) -> VkrSubmissionFinding:
    return VkrSubmissionFinding(
        code=item.check,
        level=item.level,
        message=item.message,
        file=item.file,
        line=item.line,
        blocking=False,
    )
