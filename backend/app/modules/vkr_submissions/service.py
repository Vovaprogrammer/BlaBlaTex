"""Атомарная запись и выдача неизменяемых отправок ВКР."""

from collections import defaultdict
from collections.abc import Sequence
from itertools import batched
from uuid import UUID

from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import blob_locks
from app.core.errors import AppError, ErrorCode
from app.core.events import EventPublisher
from app.core.storage import Storage
from app.modules.auth.models import User
from app.modules.builds import service as builds
from app.modules.builds import vkr as vkr_builds
from app.modules.builds.compiler import CompilerClient
from app.modules.checks.service import snapshot_for_files
from app.modules.projects import service as projects
from app.modules.projects.models import File, Project
from app.modules.projects.paths import SLIDES_PATH
from app.modules.templates.registry import Registry
from app.modules.vkr_activity import service as activity
from app.modules.vkr_outline.schemas import VkrOutline
from app.modules.vkr_submissions import review_state
from app.modules.vkr_submissions.models import (
    Submission,
    SubmissionFile,
    SubmissionPdf,
    SubmissionReview,
)
from app.modules.vkr_submissions.prepare import Document, Prepared, conflict, prepare
from app.modules.vkr_submissions.schemas import (
    ReviewDecision,
    SubmittedDocument,
    VkrReviewSummary,
    VkrSubmission,
    VkrSubmissionInfo,
    VkrSubmissionRequest,
    VkrSubmissions,
    VkrSubmittedPdf,
)
from app.modules.vkr_supervision.links import active_link
from app.modules.vkr_supervision.models import Link


def not_found() -> AppError:
    return AppError(ErrorCode.NOT_FOUND, "Отправка ВКР не найдена", 404)


async def check_access(
    session: AsyncSession, project_id: UUID, user: User, *, lock: bool = False
) -> None:
    project = await projects.get_project(session, project_id)
    if project is None or project.kind != "vkr":
        raise not_found()
    if project.owner_id == user.id:
        return
    if user.role == "teacher":
        link = await active_link(session, project_id, lock=lock)
        if link is not None and link.supervisor_id == user.id:
            return
    raise not_found()


async def _check_owner_link(
    session: AsyncSession, project_id: UUID, link_id: UUID, *, lock: bool = False
) -> Link:
    link = await active_link(session, project_id, lock=lock)
    if link is None or link.id != link_id:
        raise conflict("Подтвердите действующего руководителя", "link_changed")
    return link


def _project_info(project: Project) -> dict[str, str | int]:
    return {
        "main": project.main_file,
        "engine": project.engine,
        "template_slug": project.template_slug,
        "template_version": project.template_version,
    }


async def _documents(
    session: AsyncSession,
    project: Project,
    data: VkrSubmissionRequest,
    build_files: list[File],
) -> list[Document]:
    has_slides = any(file.path == SLIDES_PATH and file.kind == "text" for file in build_files)
    if has_slides and data.slides_build_id is None:
        raise conflict("Соберите презентацию и выберите её PDF", "slides_required")
    if not has_slides and data.slides_build_id is not None:
        raise conflict("У работы нет исходника презентации", "slides_unavailable")
    selected: list[tuple[SubmittedDocument, UUID]] = [("main", data.build_id)]
    if data.slides_build_id is not None:
        selected.append(("slides", data.slides_build_id))
    documents = []
    for kind, build_id in selected:
        build = await builds.get_owned_build(session, build_id, project.owner_id)
        if build is None or build.project_id != project.id:
            raise AppError(ErrorCode.NOT_FOUND, "Сборка не найдена", 404)
        if build.document != kind:
            raise conflict("Выберите сборку нужного документа", "wrong_document", build_id=build_id)
        documents.append(
            Document(
                kind,
                build,
                vkr_builds.build_files(build_files, project.kind, kind),
                vkr_builds.engine_for_document(project, kind),
                vkr_builds.main_file(project, kind),
            )
        )
    return documents


async def create_submission(
    session: AsyncSession,
    project: Project,
    data: VkrSubmissionRequest,
    storage: Storage,
    templates: Registry,
    events: EventPublisher,
    compiler: CompilerClient | None,
) -> tuple[VkrSubmission, bool]:
    """Два коротких захвата проекта отделены чтением лога и разбором замороженных файлов."""
    if project.kind != "vkr":
        raise not_found()
    project_id = project.id
    await projects.lock_snapshot_revision(session, project_id)
    existing = await _replay(session, project_id, data)
    if existing is not None:
        return existing, False

    await _check_owner_link(session, project_id, data.link_id)
    project_info = _project_info(project)
    rows = await projects.list_snapshot_files(session, project_id)
    versions = [(file.path, file.id, file.version) for file, _ in rows]
    documents = await _documents(
        session, project, data, [file for file, included in rows if included]
    )
    check_input = await snapshot_for_files(session, templates, project, rows)
    await session.commit()

    prepared = await prepare(
        storage, data, documents, check_input.snapshot, check_input.checks, compiler
    )

    await projects.lock_snapshot_revision(session, project_id)
    existing = await _replay(session, project_id, data)
    if existing is not None:
        return existing, False
    link = await _check_owner_link(session, project_id, data.link_id, lock=True)
    if _project_info(project) != project_info or (
        await projects.snapshot_file_versions(session, project_id) != versions
    ):
        raise conflict("Черновик изменился. Проверьте сборки и отправьте снова", "draft_changed")

    latest = await latest_submission(session, project_id)
    submission = Submission(
        project_id=project_id,
        number=1 if latest is None else latest.number + 1,
        request_id=data.request_id,
        request=data.model_dump(mode="json"),
        snapshot=project_info,
        outline=prepared.outline.model_dump(mode="json"),
        report=prepared.report.model_dump(mode="json"),
        chapter_revisions={
            section_id: chapter.model_dump(mode="json")
            for section_id, chapter in prepared.chapters.items()
        },
    )
    session.add(submission)
    await session.flush()
    pdfs = [_pdf(submission.id, document) for document in documents]
    await _save_artifacts(session, storage, submission.id, prepared, pdfs)
    await review_state.note_submission(session, submission)
    result = await _detail(session, submission, pdfs)
    await activity.commit_event(
        session,
        events,
        project_id,
        "submissions",
        project.owner_id,
        recipient_id=link.supervisor_id,
        link_id=link.id,
    )
    return result, True


async def _replay(
    session: AsyncSession, project_id: UUID, data: VkrSubmissionRequest
) -> VkrSubmission | None:
    submission = await session.scalar(
        select(Submission).where(
            Submission.project_id == project_id, Submission.request_id == data.request_id
        )
    )
    if submission is None:
        return None
    if submission.request != data.model_dump(mode="json"):
        raise conflict("Этот запрос уже создал отправку с другими данными", "request_conflict")
    return await _detail(session, submission)


def _pdf(submission_id: UUID, document: Document) -> SubmissionPdf:
    build = document.build
    assert build.pdf_sha256 is not None
    return SubmissionPdf(
        submission_id=submission_id,
        document=document.kind,
        build_id=build.id,
        filename=f"{build.pdf_name or document.kind}.pdf",
        pages=build.pages,
        pdf_sha256=build.pdf_sha256,
        synctex_sha256=build.synctex_sha256,
    )


async def _save_artifacts(
    session: AsyncSession,
    storage: Storage,
    submission_id: UUID,
    prepared: Prepared,
    pdfs: list[SubmissionPdf],
) -> None:
    required = {file.sha256 for file in prepared.files.values() if file.sha256 is not None}
    required.update(pdf.pdf_sha256 for pdf in pdfs)
    sync = {pdf.synctex_sha256 for pdf in pdfs if pdf.synctex_sha256 is not None}
    missing_sync = set()
    for sha256 in sorted(required | sync):
        await blob_locks.hold_for_write(session, sha256)
        if await storage.exists(sha256):
            continue
        if sha256 in required:
            raise conflict(
                "Файл снимка или сборки недоступен. Проверьте сборку", "artifact_missing"
            )
        missing_sync.add(sha256)
    for pdf in pdfs:
        if pdf.synctex_sha256 in missing_sync:
            pdf.synctex_sha256 = None
    session.add_all(pdfs)
    # Отдельные строки и небольшие пачки, как при записи снимка B5.5.
    for batch in batched(prepared.files.items(), 32):
        await session.execute(
            insert(SubmissionFile),
            [
                {
                    "submission_id": submission_id,
                    "path": path,
                    "data": file.model_dump(mode="json"),
                    "blob_sha256": file.sha256,
                }
                for path, file in batch
            ],
        )


async def latest_submission(session: AsyncSession, project_id: UUID) -> Submission | None:
    return await session.scalar(
        select(Submission)
        .where(Submission.project_id == project_id)
        .order_by(Submission.number.desc())
        .limit(1)
    )


async def _pdfs(
    session: AsyncSession, submission_ids: Sequence[UUID]
) -> dict[UUID, list[SubmissionPdf]]:
    result: dict[UUID, list[SubmissionPdf]] = defaultdict(list)
    if submission_ids:
        rows = await session.scalars(
            select(SubmissionPdf)
            .where(SubmissionPdf.submission_id.in_(submission_ids))
            .order_by(SubmissionPdf.document)
        )
        for pdf in rows:
            result[pdf.submission_id].append(pdf)
    return result


def _info(
    submission: Submission, pdfs: list[SubmissionPdf], decision: ReviewDecision | None = None
) -> VkrSubmissionInfo:
    data = VkrSubmissionRequest.model_validate(submission.request)
    return VkrSubmissionInfo(
        id=submission.id,
        number=submission.number,
        created_at=submission.created_at,
        message=data.message,
        pdfs=[VkrSubmittedPdf.model_validate(pdf, from_attributes=True) for pdf in pdfs],
        decision=decision,
    )


async def _detail(
    session: AsyncSession, submission: Submission, pdfs: list[SubmissionPdf] | None = None
) -> VkrSubmission:
    if pdfs is None:
        pdfs = (await _pdfs(session, [submission.id]))[submission.id]
    outline = VkrOutline.model_validate(submission.outline)
    data = VkrSubmissionRequest.model_validate(submission.request)
    reviewed = await session.get(SubmissionReview, submission.id)
    return VkrSubmission(
        **_info(submission, pdfs, reviewed.decision if reviewed else None).model_dump(),
        outline=outline,
        focus_section_ids=data.focus_section_ids,
        chapters=await review_state.chapter_states(session, submission, outline),
    )


async def find_submission(session: AsyncSession, project_id: UUID, sid: UUID) -> Submission:
    submission = await session.scalar(
        select(Submission).where(Submission.project_id == project_id, Submission.id == sid)
    )
    if submission is None:
        raise not_found()
    return submission


async def get_submission(
    session: AsyncSession, project_id: UUID, sid: UUID, user: User
) -> Submission:
    await check_access(session, project_id, user)
    return await find_submission(session, project_id, sid)


async def get_detail(
    session: AsyncSession, project_id: UUID, sid: UUID, user: User
) -> VkrSubmission:
    return await _detail(session, await get_submission(session, project_id, sid, user))


async def get_pdf(
    session: AsyncSession, project_id: UUID, sid: UUID, user: User, document: SubmittedDocument
) -> SubmissionPdf:
    await get_submission(session, project_id, sid, user)
    pdf = await session.get(SubmissionPdf, (sid, document))
    if pdf is None:
        raise AppError(ErrorCode.NOT_FOUND, "В отправке нет этого PDF", 404)
    return pdf


async def list_submissions(
    session: AsyncSession, project_id: UUID, user: User, before: UUID | None, limit: int
) -> VkrSubmissions:
    await check_access(session, project_id, user)
    statement = select(Submission).where(Submission.project_id == project_id)
    if before is not None:
        anchor = await find_submission(session, project_id, before)
        statement = statement.where(Submission.number < anchor.number)
    rows = list(
        await session.scalars(statement.order_by(Submission.number.desc()).limit(limit + 1))
    )
    page = rows[:limit]
    ids = [item.id for item in page]
    pdfs = await _pdfs(session, ids)
    reviewed = await session.execute(
        select(SubmissionReview.submission_id, SubmissionReview.decision).where(
            SubmissionReview.submission_id.in_(ids)
        )
    )
    decisions = {sid: decision for sid, decision in reviewed}
    summaries = await review_state.summaries(session, [project_id])
    return VkrSubmissions(
        items=[_info(item, pdfs[item.id], decisions.get(item.id)) for item in page],
        has_more=len(rows) > limit,
        review=summaries.get(project_id, VkrReviewSummary()),
    )
