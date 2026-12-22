"""Прогон предложения в изоляции на реальном Postgres и без внешней модели."""

import asyncio
import io
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from fastapi import FastAPI
from httpx import AsyncClient, Request, Response
from pdfminer.high_level import extract_text
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from taskiq.exceptions import SendTaskError

from app.core.config import BACKEND_DIR, Settings
from app.core.db import get_db_sessionmaker
from app.core.errors import AppError, ErrorCode
from app.core.events import EventType
from app.modules.agent.contract import ModelUsage, RunAgent, RunRequest, RunResult
from app.modules.blobs import service as blobs
from app.modules.builds.compiler import CompilerClient
from app.modules.llm.models import Usage
from app.modules.materials import service as materials
from app.modules.projects import service as projects
from app.modules.projects.history import ProjectChange
from app.modules.projects.tools import ToolError, ToolErrorCode
from app.modules.vkr_proposals import runner, snapshot
from app.modules.vkr_proposals.models import Proposal, ProposalSnapshotFile
from app.modules.vkr_proposals.router import get_enqueue_proposal
from app.modules.vkr_proposals.schemas import VkrProposalHunk
from tests.build_worker import BuildWorker
from tests.fake_compiler import PDF, FakeCompiler
from tests.fake_events import FakeEvents
from tests.helpers import TEST_TEMPLATES, CreateProject, SignUp
from tests.test_bearer_auth import issue_token
from tests.test_build_compiler import PIXEL_PNG

PROJECTS = "/api/v1/projects"
CHAPTER = "chapters/intro.tex"
BASE_TEXT = "\\chapter*{Введение}\nБазовый текст.\nОтдельная строка.\n"
CHANGED_TEXT = BASE_TEXT.replace("Базовый текст.", "Текст предложения.")
EDITOR_TEXT = BASE_TEXT.replace("Отдельная строка.", "Правка студента.")


@pytest.fixture
def proposal_queue(app: FastAPI) -> list[UUID]:
    ids: list[UUID] = []

    async def enqueue(proposal_id: UUID) -> None:
        ids.append(proposal_id)

    app.dependency_overrides[get_enqueue_proposal] = lambda: enqueue
    return ids


@pytest.fixture
async def project_url(create_project: CreateProject) -> str:
    return f"{PROJECTS}/{(await create_project('test-vkr'))['id']}"


@pytest.fixture
def execute_proposal(
    app: FastAPI, events: FakeEvents, db_settings: Settings
) -> Callable[[UUID, RunAgent, FakeCompiler], Awaitable[None]]:
    async def execute(proposal_id: UUID, agent: RunAgent, fake: FakeCompiler) -> None:
        compiler = fake.client()
        async with compiler.http:
            await runner.execute(
                proposal_id,
                sessionmaker=app.dependency_overrides[get_db_sessionmaker](),
                storage=app.state.storage,
                events=events,
                compiler=compiler,
                run_agent=agent,
                settings=db_settings,
            )

    return execute


async def write_chapter(client: AsyncClient, project_url: str, text: str) -> None:
    url = f"{project_url}/files/{CHAPTER}"
    current = await client.get(url)
    saved = await client.put(
        url,
        content=text,
        headers={"If-Match": current.headers["etag"], "Content-Type": "text/plain"},
    )
    assert saved.status_code == 200, saved.text


def model_result(text: str = "Проверен черновик.") -> RunResult:
    return RunResult(
        status="done",
        text=text,
        usage=ModelUsage(model="test", tokens_in=1, tokens_out=1, cost=Decimal(0)),
    )


async def test_proposal_builds_a_snapshot_while_editor_remains_available(
    user_client: AsyncClient,
    project_url: str,
    proposal_queue: list[UUID],
    execute_proposal: Callable[[UUID, RunAgent, FakeCompiler], Awaitable[None]],
    build_worker: BuildWorker,
    db_session: AsyncSession,
    events: FakeEvents,
) -> None:
    await write_chapter(user_client, project_url, BASE_TEXT)
    uploaded = await user_client.post(
        f"{project_url}/upload",
        data={"dir": "materials"},
        files={"files": ("probe.png", PIXEL_PNG)},
    )
    assert uploaded.status_code == 200, uploaded.text
    material = await projects.read_file(
        db_session, UUID(project_url.rsplit("/", 1)[-1]), "materials/probe.png"
    )
    assert material.blob_sha256 is not None
    claim = await materials.claim(db_session, material.id)
    assert claim is not None
    saved = await materials.save_result(
        db_session,
        material.id,
        claim,
        materials.Outcome(status="ready", text="Материал в базовой редакции", method="image"),
    )
    assert saved
    await db_session.commit()
    assert (await user_client.post(f"{project_url}/builds")).status_code == 202
    await build_worker.run()
    original_build = (await user_client.get(f"{project_url}/builds/latest")).json()["id"]
    outline = (await user_client.get(f"{project_url}/vkr/outline")).json()
    section = outline["sections"][0]["section_id"]

    url = f"{project_url}/vkr/proposals"
    response = await user_client.post(url, json={"text": "Исправь фразу.", "section_id": section})
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "queued"
    proposal_id = proposal_queue[0]
    detail_url = f"{url}/{proposal_id}"
    assert (await user_client.get(f"{detail_url}/preview")).status_code == 404
    metadata = await db_session.scalar(select(Proposal.snapshot).where(Proposal.id == proposal_id))
    assert metadata is not None and "files" not in metadata
    material_snapshot = await db_session.get(
        ProposalSnapshotFile, (proposal_id, "materials/probe.png")
    )
    assert material_snapshot is not None
    assert material_snapshot.data["sha256"] == material.blob_sha256

    # Вход исчез из рабочих файлов в том же changeset. Ссылка снимка держит blob.
    assert (await user_client.delete(f"{project_url}/files/materials/probe.png")).status_code == 204
    assert await blobs.referenced(db_session, [material.blob_sha256]) == {material.blob_sha256}
    profile_url = "/api/v1/profile"
    profile = (await user_client.get(profile_url)).json()
    updated = await user_client.put(profile_url, json={**profile, "last_name": "Новая фамилия"})
    assert updated.status_code == 200, updated.text
    events.published.clear()
    invocations = 0

    async def model(request: RunRequest) -> RunResult:
        nonlocal invocations
        invocations += 1
        assert CHAPTER in request.history[-1].text
        assert "Введение" in request.history[-1].text
        assert (await request.tools.get_profile()).last_name == profile["last_name"]
        assert (await request.tools.get_template_guide()).slug == "test-vkr"
        assert "Базовый текст." in (await request.tools.read_file(CHAPTER)).text
        original_material = await request.tools.read_material("materials/probe.png")
        assert original_material.text == "Материал в базовой редакции"
        await request.tools.edit_file(CHAPTER, "Базовый текст.", "Текст предложения.")
        await write_chapter(user_client, project_url, EDITOR_TEXT)
        assert "Правка студента." not in (await request.tools.read_file(CHAPTER)).text
        await request.events.delta("Конфиденциальная фраза")
        return model_result()

    fake = FakeCompiler()
    await execute_proposal(proposal_id, model, fake)
    await execute_proposal(proposal_id, model, fake)
    assert invocations == 1
    assert fake.requests[0].files()[CHAPTER] == CHANGED_TEXT.encode()
    assert fake.requests[0].files()["materials/probe.png"] == PIXEL_PNG
    assert (await user_client.get(f"{project_url}/files/{CHAPTER}")).text == EDITOR_TEXT
    assert (await user_client.get(f"{project_url}/builds/latest")).json()["id"] == original_build
    assert EventType.RUN_DELTA not in events.types
    assert EventType.PROJECT_LOCKED not in events.types

    detail = (await user_client.get(detail_url)).json()
    assert detail["status"] == "done", detail
    assert detail["build"]["has_pdf"]
    assert detail["hunks"][0]["after"] == "Текст предложения.\n"
    preview = await user_client.get(f"{detail_url}/preview")
    assert preview.content == PDF
    assert preview.headers["content-type"] == "application/pdf"
    assert not await blobs.referenced(db_session, [material.blob_sha256])
    retained = await db_session.scalars(
        select(ProposalSnapshotFile.path).where(ProposalSnapshotFile.proposal_id == proposal_id)
    )
    assert list(retained) == [CHAPTER]
    token = await issue_token(user_client)
    bearer = {"Authorization": f"Bearer {token['token']}"}
    assert (await user_client.get(detail_url, headers=bearer)).status_code == 403
    assert (await user_client.get(f"{detail_url}/preview", headers=bearer)).status_code == 403

    assert (await user_client.delete(project_url)).status_code == 204
    assert await db_session.scalar(select(Proposal).where(Proposal.id == proposal_id)) is None


async def test_proposal_access_and_queue_failure(
    app: FastAPI,
    user_client: AsyncClient,
    project_url: str,
    proposal_queue: list[UUID],
    sign_up: SignUp,
) -> None:
    url = f"{project_url}/vkr/proposals"
    assert (await user_client.post(url, json={"text": "Уточни описание."})).status_code == 202
    assert (await user_client.get(url, params={"before": str(uuid4())})).status_code == 422
    assert len((await user_client.get(url)).json()["items"]) == 1

    async def unavailable(proposal_id: UUID) -> None:
        raise SendTaskError

    app.dependency_overrides[get_enqueue_proposal] = lambda: unavailable
    assert (await user_client.post(url, json={"text": "Следующая правка."})).status_code == 500
    assert len((await user_client.get(url)).json()["items"]) == 1
    await sign_up("foreign-proposal@example.com")
    assert (await user_client.get(url)).status_code == 404
    assert (await user_client.get(f"{url}/{proposal_queue[0]}/preview")).status_code == 404


async def test_sweep_closes_abandoned_proposals_and_requeues_lost(
    app: FastAPI,
    db_session: AsyncSession,
    user_client: AsyncClient,
    project_url: str,
    proposal_queue: list[UUID],
    events: FakeEvents,
) -> None:
    url = f"{project_url}/vkr/proposals"
    for text in ("Потерянная задача.", "Прерванный прогон."):
        response = await user_client.post(url, json={"text": text})
        assert response.status_code == 202, response.text
    lost, stopped = proposal_queue
    old = datetime.now(UTC) - timedelta(seconds=runner.RUN_TIMEOUT_S + 120)
    await db_session.execute(
        update(Proposal).where(Proposal.id == lost).values(last_enqueued_at=old)
    )
    await db_session.execute(
        update(Proposal).where(Proposal.id == stopped).values(status="running", started_at=old)
    )
    await db_session.commit()
    requeued: list[UUID] = []

    async def enqueue(proposal_id: UUID) -> None:
        requeued.append(proposal_id)

    await runner.sweep(app.dependency_overrides[get_db_sessionmaker](), events, enqueue)
    assert requeued == [lost]
    await runner.sweep(app.dependency_overrides[get_db_sessionmaker](), events, enqueue)
    assert requeued == [lost]
    response = await user_client.get(f"{url}/{stopped}")
    assert response.json()["status"] == "failed"
    assert response.json()["error"] == runner.INTERRUPTED_MESSAGE
    assert await db_session.scalar(select(Proposal.snapshot).where(Proposal.id == stopped)) is None


async def edit_model(request: RunRequest) -> RunResult:
    await request.tools.edit_file(CHAPTER, "Базовый текст.", "Текст предложения.")
    await request.tools.write_file("notes.tex", "Добавленный файл.")
    return model_result()


async def test_hunk_decisions_keep_same_file_edits_and_integrate_with_history(
    user_client: AsyncClient,
    project_url: str,
    proposal_queue: list[UUID],
    execute_proposal: Callable[[UUID, RunAgent, FakeCompiler], Awaitable[None]],
    events: FakeEvents,
) -> None:
    await write_chapter(user_client, project_url, BASE_TEXT)
    url = f"{project_url}/vkr/proposals"
    response = await user_client.post(url, json={"text": "Исправь фразу."})
    assert response.status_code == 202, response.text
    proposal_id = proposal_queue[0]
    await execute_proposal(proposal_id, edit_model, FakeCompiler())
    detail = f"{url}/{proposal_id}"
    hunks = {hunk["path"]: hunk for hunk in (await user_client.get(detail)).json()["hunks"]}
    hunk_url = f"{detail}/hunks/{hunks[CHAPTER]['id']}"
    note_url = f"{detail}/hunks/{hunks['notes.tex']['id']}"

    await write_chapter(user_client, project_url, f"Новая строка.\n{EDITOR_TEXT}")
    before = len((await user_client.get(f"{project_url}/changesets")).json()["items"])
    events.published.clear()
    accept = await user_client.put(hunk_url, json={"decision": "accept"})
    assert accept.status_code == 200, accept.text
    assert accept.json()["status"] == "accepted"
    changeset_id = accept.json()["changeset_id"]
    assert changeset_id is not None
    again = await user_client.put(hunk_url, json={"decision": "accept"})
    assert again.json() == accept.json()
    assert events.types.count(EventType.FILE_CHANGED) == 1
    assert (await user_client.put(hunk_url, json={"decision": "reject"})).status_code == 409
    reject = await user_client.put(note_url, json={"decision": "reject"})
    assert reject.json()["status"] == "rejected"
    assert (await user_client.put(note_url, json={"decision": "reject"})).json() == reject.json()
    assert (await user_client.get(f"{project_url}/files/notes.tex")).status_code == 404

    live_text = f"Новая строка.\n{EDITOR_TEXT}".replace("Базовый текст.", "Текст предложения.")
    assert (await user_client.get(f"{project_url}/files/{CHAPTER}")).text == live_text
    changes = (await user_client.get(f"{project_url}/changesets")).json()["items"]
    assert len(changes) == before + 1 and changes[0]["id"] == changeset_id
    undo = await user_client.post(f"/api/v1/changesets/{changeset_id}/revert")
    assert undo.status_code == 201, undo.text
    assert (
        await user_client.get(f"{project_url}/files/{CHAPTER}")
    ).text == f"Новая строка.\n{EDITOR_TEXT}"
    assert (await user_client.put(hunk_url, json={"decision": "accept"})).json() == accept.json()


async def test_changed_hunk_becomes_stale_without_working_changes(
    user_client: AsyncClient,
    project_url: str,
    proposal_queue: list[UUID],
    execute_proposal: Callable[[UUID, RunAgent, FakeCompiler], Awaitable[None]],
    events: FakeEvents,
) -> None:
    await write_chapter(user_client, project_url, BASE_TEXT)
    url = f"{project_url}/vkr/proposals"
    response = await user_client.post(url, json={"text": "Исправь фразу."})
    assert response.status_code == 202, response.text
    await execute_proposal(proposal_queue[0], edit_model, FakeCompiler())
    detail = f"{url}/{proposal_queue[0]}"
    hunk = (await user_client.get(detail)).json()["hunks"][0]
    hunk_url = f"{detail}/hunks/{hunk['id']}"
    changed = BASE_TEXT.replace("Базовый текст.", "Изменено студентом.")
    await write_chapter(user_client, project_url, changed)
    events.published.clear()
    for _ in range(2):
        stale = await user_client.put(hunk_url, json={"decision": "accept"})
        assert stale.status_code == 409, stale.text
        assert stale.json()["error"]["code"] == "proposal_conflict"
        assert stale.json()["error"]["details"]["status"] == "stale"
    assert (await user_client.get(detail)).json()["hunks"][0]["status"] == "stale"
    assert (await user_client.get(f"{project_url}/files/{CHAPTER}")).text == changed
    assert events.types == [EventType.VKR_PROPOSAL_UPDATED]


async def test_file_write_and_hunk_decision_rollback_together(
    user_client: AsyncClient,
    project_url: str,
    proposal_queue: list[UUID],
    execute_proposal: Callable[[UUID, RunAgent, FakeCompiler], Awaitable[None]],
    monkeypatch: pytest.MonkeyPatch,
    events: FakeEvents,
) -> None:
    await write_chapter(user_client, project_url, BASE_TEXT)
    url = f"{project_url}/vkr/proposals"
    response = await user_client.post(url, json={"text": "Исправь фразу."})
    assert response.status_code == 202, response.text
    await execute_proposal(proposal_queue[0], edit_model, FakeCompiler())
    detail = f"{url}/{proposal_queue[0]}"
    hunk = (await user_client.get(detail)).json()["hunks"][0]
    hunk_url = f"{detail}/hunks/{hunk['id']}"
    original_save = ProjectChange.save

    async def fail_after_save(change: ProjectChange) -> None:
        await original_save(change)
        raise AppError(ErrorCode.INTERNAL, "Тестовый сбой после записи.", 500)

    events.published.clear()
    with monkeypatch.context() as patch:
        patch.setattr(ProjectChange, "save", fail_after_save)
        response = await user_client.put(hunk_url, json={"decision": "accept"})
    assert response.status_code == 500, response.text
    assert (await user_client.get(detail)).json()["hunks"][0]["status"] == "pending"
    assert (await user_client.get(f"{project_url}/files/{CHAPTER}")).text == BASE_TEXT
    assert not events.types
    assert (await user_client.put(hunk_url, json={"decision": "accept"})).status_code == 200


@pytest.fixture
async def live_project_url(live_app: FastAPI, live_client: AsyncClient) -> AsyncIterator[str]:
    async def enqueue(proposal_id: UUID) -> None:
        return None

    live_app.dependency_overrides[get_enqueue_proposal] = lambda: enqueue
    project = await live_client.post(
        PROJECTS,
        json={
            "title": "Синтетическая ВКР",
            "template_slug": "test-vkr",
            "fields": TEST_TEMPLATES["test-vkr"],
        },
    )
    assert project.status_code == 201, project.text
    me = (await live_client.get("/api/v1/auth/me")).json()
    owner_id = UUID(me["user"]["id"])
    try:
        yield f"{PROJECTS}/{project.json()['id']}"
    finally:
        # После удаления пользователя usage становится анонимным; тестовые расходы
        # удаляем до teardown live_client, чтобы другие сценарии не видели эти токены.
        async with live_app.state.db_sessionmaker() as session:
            await session.execute(delete(Usage).where(Usage.user_id == owner_id))
            await session.commit()


async def test_parallel_accepts_create_one_changeset(
    live_app: FastAPI, live_client: AsyncClient, db_settings: Settings, live_project_url: str
) -> None:
    project_url = live_project_url
    await write_chapter(live_client, project_url, BASE_TEXT)
    url = f"{project_url}/vkr/proposals"
    created = await live_client.post(url, json={"text": "Исправь фразу."})
    assert created.status_code == 202, created.text
    proposal_id = UUID(created.json()["id"])
    compiler = FakeCompiler().client()
    async with compiler.http:
        await runner.execute(
            proposal_id,
            sessionmaker=live_app.state.db_sessionmaker,
            storage=live_app.state.storage,
            events=FakeEvents(),
            compiler=compiler,
            run_agent=edit_model,
            settings=db_settings,
        )
    detail = f"{url}/{proposal_id}"
    hunk = (await live_client.get(detail)).json()["hunks"][0]
    hunk_url = f"{detail}/hunks/{hunk['id']}"
    before = len((await live_client.get(f"{project_url}/changesets")).json()["items"])
    first, second = await asyncio.gather(
        live_client.put(hunk_url, json={"decision": "accept"}),
        live_client.put(hunk_url, json={"decision": "accept"}),
    )
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert first.json()["changeset_id"] is not None
    assert len((await live_client.get(f"{project_url}/changesets")).json()["items"]) == before + 1


async def test_removing_project_interrupts_proposal_model(
    live_app: FastAPI,
    live_client: AsyncClient,
    db_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    live_project_url: str,
) -> None:
    monkeypatch.setattr(runner, "STATE_POLL_S", 0.02)
    project_url = live_project_url
    url = f"{project_url}/vkr/proposals"
    created = await live_client.post(url, json={"text": "Исправь фразу."})
    assert created.status_code == 202, created.text
    proposal_id = UUID(created.json()["id"])
    model_started, model_stopped = asyncio.Event(), asyncio.Event()

    async def model(request: RunRequest) -> RunResult:
        model_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            if request.cancel.is_set():
                model_stopped.set()
        return model_result()

    fake = FakeCompiler()
    compiler = fake.client()
    events = FakeEvents()
    async with compiler.http:
        job = asyncio.create_task(
            runner.execute(
                proposal_id,
                sessionmaker=live_app.state.db_sessionmaker,
                storage=live_app.state.storage,
                events=events,
                compiler=compiler,
                run_agent=model,
                settings=db_settings,
            )
        )
        try:
            await asyncio.wait_for(model_started.wait(), timeout=3)
            assert (await live_client.delete(project_url)).status_code == 204
            await asyncio.wait_for(job, timeout=3)
        finally:
            if not job.done():
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)
    assert model_stopped.is_set()
    assert not fake.requests
    assert events.types == [EventType.VKR_PROPOSAL_UPDATED]
    assert (await live_client.get(f"{url}/{proposal_id}")).status_code == 404


@pytest.mark.parametrize(
    ("base", "after", "current"),
    [
        ("A\nB\nA\n", "Y\n", "A\nX\nA\nB\n"),
        ("A\nB\n", "Proposed", "A\nB\nStudent\n"),
    ],
)
def test_rebase_rejects_replaced_occurrence_or_removed_newline(
    base: str, after: str, current: str
) -> None:
    hunk = VkrProposalHunk(
        id=uuid4(),
        path=CHAPTER,
        start_line=2,
        before="B\n",
        after=after,
        status="pending",
        changeset_id=None,
    )
    with pytest.raises(AppError) as error:
        snapshot.apply_hunk(hunk, base, current)
    assert error.value.code == ErrorCode.PROPOSAL_CONFLICT


def test_rebase_preserves_an_independent_append_with_line_boundary() -> None:
    hunk = VkrProposalHunk(
        id=uuid4(),
        path=CHAPTER,
        start_line=2,
        before="B\n",
        after="Proposed\n",
        status="pending",
        changeset_id=None,
    )
    base = "A\nB\n"
    current = base + "Student\n"
    assert snapshot.apply_hunk(hunk, base, current) == "A\nProposed\nStudent\n"


def test_rebase_of_repetitive_text_preserves_independent_edit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_quadratic_comparison(*args: object) -> None:
        pytest.fail("При применении фрагмента нужен линейный поиск.")

    monkeypatch.setattr(snapshot, "SequenceMatcher", no_quadratic_comparison)
    base = "".join(f"{index:03d}\n" for index in range(200)) * 2000
    current = "Студент\n" + base[4:]
    hunk = VkrProposalHunk(
        id=uuid4(),
        path=CHAPTER,
        start_line=2,
        before="001\n",
        after="Новая строка\n",
        status="pending",
        changeset_id=None,
    )
    assert snapshot.apply_hunk(hunk, base, current) == current.replace("001\n", "Новая строка\n", 1)


async def test_snapshot_migration_restores_files_and_scan_capacity(
    user_client: AsyncClient, project_url: str, proposal_queue: list[UUID], db_session: AsyncSession
) -> None:
    await write_chapter(user_client, project_url, BASE_TEXT)
    scan = await user_client.put(
        f"{project_url}/vkr/scans/title", files={"file": ("title.pdf", PDF)}
    )
    assert scan.status_code == 200, scan.text
    created = await user_client.post(
        f"{project_url}/vkr/proposals", json={"text": "Исправь фразу."}
    )
    assert created.status_code == 202, created.text
    proposal_id = proposal_queue[0]
    project_id = UUID(project_url.rsplit("/", 1)[-1])
    expected_size = await projects.project_size(db_session, project_id)

    config = Config(toml_file=BACKEND_DIR / "pyproject.toml")
    revision = ScriptDirectory.from_config(config).get_revision("3c971bda6ec8")
    assert revision is not None

    def round_trip(session: Session) -> None:
        context = MigrationContext.configure(session.connection())
        with Operations.context(context):
            revision.module.downgrade()
            legacy = session.scalar(select(Proposal.snapshot).where(Proposal.id == proposal_id))
            assert legacy is not None and "files" in legacy and "total_bytes" not in legacy
            revision.module.upgrade()

    await db_session.run_sync(round_trip)
    current = await db_session.scalar(select(Proposal.snapshot).where(Proposal.id == proposal_id))
    assert current is not None and current["total_bytes"] == expected_size
    assert "files" not in current
    file = await db_session.get(ProposalSnapshotFile, (proposal_id, CHAPTER))
    assert file is not None and file.data["content"] == BASE_TEXT


async def test_draft_capacity_counts_signed_scans(
    user_client: AsyncClient,
    project_url: str,
    proposal_queue: list[UUID],
    execute_proposal: Callable[[UUID, RunAgent, FakeCompiler], Awaitable[None]],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scan = await user_client.put(
        f"{project_url}/vkr/scans/title", files={"file": ("title.pdf", PDF)}
    )
    assert scan.status_code == 200, scan.text
    project_id = UUID(project_url.rsplit("/", 1)[-1])
    limit = await projects.project_size(db_session, project_id)
    monkeypatch.setattr(projects, "PROJECT_MAX_BYTES", limit)
    created = await user_client.post(
        f"{project_url}/vkr/proposals", json={"text": "Исправь фразу."}
    )
    assert created.status_code == 202, created.text

    async def model(request: RunRequest) -> RunResult:
        with pytest.raises(ToolError) as error:
            await request.tools.write_file("a.tex", "1")
        assert error.value.code == ToolErrorCode.PAYLOAD_TOO_LARGE
        await request.tools.delete_file(CHAPTER)
        await request.tools.write_file("a.tex", "1")
        return model_result()

    await execute_proposal(proposal_queue[0], model, FakeCompiler())
    url = f"{project_url}/vkr/proposals/{proposal_queue[0]}"
    detail = (await user_client.get(url)).json()
    assert detail["status"] == "done", detail
    assert [hunk["path"] for hunk in detail["hunks"]] == ["a.tex", CHAPTER]


async def test_one_owner_cannot_spend_quota_on_concurrent_proposals(
    live_app: FastAPI, live_client: AsyncClient, db_settings: Settings, live_project_url: str
) -> None:
    other = await live_client.post(
        PROJECTS,
        json={
            "title": "Другая ВКР",
            "template_slug": "test-vkr",
            "fields": TEST_TEMPLATES["test-vkr"],
        },
    )
    assert other.status_code == 201, other.text
    other_url = f"{PROJECTS}/{other.json()['id']}"
    proposals: list[tuple[str, UUID]] = []
    for project_url in (live_project_url, other_url):
        url = f"{project_url}/vkr/proposals"
        created = await live_client.post(url, json={"text": "Исправь фразу."})
        assert created.status_code == 202, created.text
        assert created.json()["queue_position"] == len(proposals) + 1
        proposals.append((url, UUID(created.json()["id"])))
    started, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def model(request: RunRequest) -> RunResult:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return model_result()

    settings = db_settings.model_copy(update={"llm_daily_token_limit": 2})
    compiler = FakeCompiler().client()

    async def run(proposal_id: UUID) -> None:
        await runner.execute(
            proposal_id,
            sessionmaker=live_app.state.db_sessionmaker,
            storage=live_app.state.storage,
            events=FakeEvents(),
            compiler=compiler,
            run_agent=model,
            settings=settings,
        )

    async with compiler.http:
        jobs = {asyncio.create_task(run(pid)): (url, pid) for url, pid in proposals}
        try:
            await asyncio.wait_for(started.wait(), timeout=3)
            done, _ = await asyncio.wait(jobs, timeout=3, return_when=asyncio.FIRST_COMPLETED)
            assert len(done) == 1
            blocked_url, blocked = jobs[next(iter(done))]
            assert blocked == proposals[1][1]
            waiting = (await live_client.get(f"{blocked_url}/{blocked}")).json()
            assert waiting["status"] == "queued" and waiting["queue_position"] == 1
            assert (await live_client.get(blocked_url)).json()["items"][0]["queue_position"] == 1
            await write_chapter(live_client, live_project_url, EDITOR_TEXT)
        finally:
            release.set()
            await asyncio.wait_for(asyncio.gather(*jobs), timeout=3)
        await run(blocked)
    failed = (await live_client.get(f"{blocked_url}/{blocked}")).json()
    assert failed["status"] == "failed"
    assert "лимит" in failed["error"].lower()
    assert calls == 1


async def test_usage_survives_project_deletion_during_proposal_preview(
    live_app: FastAPI,
    live_client: AsyncClient,
    db_settings: Settings,
    live_project_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runner, "STATE_POLL_S", 0.02)
    me = (await live_client.get("/api/v1/auth/me")).json()
    owner_id = UUID(me["user"]["id"])
    url = f"{live_project_url}/vkr/proposals"
    created = await live_client.post(url, json={"text": "Исправь фразу."})
    assert created.status_code == 202, created.text
    proposal_id = UUID(created.json()["id"])
    compilation_started = asyncio.Event()

    async def model(request: RunRequest) -> RunResult:
        return model_result()

    async def compiler_reply(request: Request) -> Response:
        compilation_started.set()
        await asyncio.Event().wait()
        return Response(500)

    fake = FakeCompiler(respond=compiler_reply)
    compiler = fake.client()
    async with compiler.http:
        job = asyncio.create_task(
            runner.execute(
                proposal_id,
                sessionmaker=live_app.state.db_sessionmaker,
                storage=live_app.state.storage,
                events=FakeEvents(),
                compiler=compiler,
                run_agent=model,
                settings=db_settings,
            )
        )
        try:
            await asyncio.wait_for(compilation_started.wait(), timeout=3)
            assert (await live_client.delete(live_project_url)).status_code == 204
            await asyncio.wait_for(job, timeout=3)
        finally:
            if not job.done():
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)
    async with live_app.state.db_sessionmaker() as session:
        charged = await session.scalar(select(Usage).where(Usage.user_id == owner_id))
        assert charged is not None and (charged.tokens_in, charged.tokens_out, charged.runs) == (
            1,
            1,
            1,
        )
        assert not await session.get(Proposal, proposal_id)


@pytest.mark.compiler
async def test_real_compiler_keeps_proposal_pdf_out_of_working_build(
    app: FastAPI,
    user_client: AsyncClient,
    project_url: str,
    proposal_queue: list[UUID],
    compiler: CompilerClient,
    build_worker: BuildWorker,
    db_settings: Settings,
    events: FakeEvents,
) -> None:
    original = "Original chapter marker ZXQ123."
    drafted = "Proposed chapter marker JKL456."
    await write_chapter(user_client, project_url, f"\\chapter{{Introduction}}\n{original}\n")
    build_worker.compiler = compiler
    queued = await user_client.post(f"{project_url}/builds")
    assert queued.status_code == 202, queued.text
    build_id = queued.json()["id"]
    await build_worker.run()
    work_before = await user_client.get(f"/api/v1/builds/{build_id}/pdf")
    assert work_before.status_code == 200, work_before.text

    url = f"{project_url}/vkr/proposals"
    response = await user_client.post(url, json={"text": "Исправь фразу."})
    assert response.status_code == 202, response.text
    proposal_id = proposal_queue[0]

    async def model(request: RunRequest) -> RunResult:
        await request.tools.edit_file(CHAPTER, original, drafted)
        return model_result()

    await runner.execute(
        proposal_id,
        sessionmaker=app.dependency_overrides[get_db_sessionmaker](),
        storage=app.state.storage,
        events=events,
        compiler=compiler,
        run_agent=model,
        settings=db_settings,
    )
    detail = await user_client.get(f"{url}/{proposal_id}")
    assert detail.json()["build"]["status"] == "ok", detail.text
    preview = await user_client.get(f"{url}/{proposal_id}/preview")
    assert preview.status_code == 200, preview.text

    assert (await user_client.get(f"{project_url}/builds/latest")).json()["id"] == build_id
    work_after = await user_client.get(f"/api/v1/builds/{build_id}/pdf")
    assert work_after.content == work_before.content
    work_text = extract_text(io.BytesIO(work_after.content))
    draft_text = extract_text(io.BytesIO(preview.content))
    assert original in work_text and drafted not in work_text
    assert drafted in draft_text and original not in draft_text


async def test_queue_position_is_captured_before_delivery(
    app: FastAPI,
    user_client: AsyncClient,
    project_url: str,
    execute_proposal: Callable[[UUID, RunAgent, FakeCompiler], Awaitable[None]],
) -> None:
    async def immediate(proposal_id: UUID) -> None:
        await execute_proposal(proposal_id, edit_model, FakeCompiler())

    app.dependency_overrides[get_enqueue_proposal] = lambda: immediate
    await write_chapter(user_client, project_url, BASE_TEXT)
    url = f"{project_url}/vkr/proposals"
    response = await user_client.post(url, json={"text": "Исправь фразу."})
    assert response.status_code == 202
    info = response.json()
    assert info["status"] == "queued" and info["queue_position"] == 1
    completed = (await user_client.get(f"{url}/{info['id']}")).json()
    assert completed["status"] == "done" and completed["queue_position"] is None


async def test_proposal_limit_does_not_claim_saved_edits(
    user_client: AsyncClient,
    project_url: str,
    proposal_queue: list[UUID],
    execute_proposal: Callable[[UUID, RunAgent, FakeCompiler], Awaitable[None]],
    monkeypatch: pytest.MonkeyPatch,
    db_settings: Settings,
) -> None:
    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel

    from app.modules.agent import runner as agent_runner

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[DeltaToolCalls]:
        yield {
            0: DeltaToolCall(
                "edit_file",
                '{"path":"chapters/intro.tex","old":"Базовый текст.","new":"Текст предложения."}',
                tool_call_id="edit",
            )
        }

    async def run(request: RunRequest) -> RunResult:
        result = await agent_runner.run_agent(request)
        assert "Текст предложения." in (await request.tools.read_file(CHAPTER)).text
        return result

    settings = db_settings.model_copy(update={"agent_run_max_requests": 1})
    monkeypatch.setattr(agent_runner, "get_settings", lambda: settings)
    monkeypatch.setattr(agent_runner, "get_model", lambda *_: FunctionModel(stream_function=stream))
    await write_chapter(user_client, project_url, BASE_TEXT)
    url = f"{project_url}/vkr/proposals"
    response = await user_client.post(url, json={"text": "Исправь фразу."})
    assert response.status_code == 202
    [proposal_id] = proposal_queue
    await execute_proposal(proposal_id, run, FakeCompiler())
    detail = (await user_client.get(f"{url}/{proposal_id}")).json()
    assert detail["status"] == "failed" and not detail["hunks"]
    assert detail["error"].startswith(agent_runner.REQUEST_LIMIT_ERROR)
    assert "сохранены" not in detail["error"] and "следующим сообщением" not in detail["error"]
    assert (await user_client.get(f"{project_url}/files/{CHAPTER}")).text == BASE_TEXT
