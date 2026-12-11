"""Прогон предложения в изоляции на реальном Postgres и без внешней модели."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from taskiq.exceptions import SendTaskError

from app.core.config import Settings
from app.core.db import get_db_sessionmaker
from app.core.events import EventType
from app.modules.agent.contract import ModelUsage, RunAgent, RunRequest, RunResult
from app.modules.blobs import service as blobs
from app.modules.materials import service as materials
from app.modules.projects import service as projects
from app.modules.vkr_proposals import runner
from app.modules.vkr_proposals.models import Proposal
from app.modules.vkr_proposals.router import get_enqueue_proposal
from tests.build_worker import BuildWorker
from tests.fake_compiler import PDF, FakeCompiler
from tests.fake_events import FakeEvents
from tests.helpers import CreateProject, SignUp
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
                templates=app.state.templates,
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

    # Вход исчез из рабочих файлов в том же changeset. Ссылка снимка держит blob.
    assert (await user_client.delete(f"{project_url}/files/materials/probe.png")).status_code == 204
    assert await blobs.referenced(db_session, [material.blob_sha256]) == {material.blob_sha256}
    events.published.clear()
    invocations = 0

    async def model(request: RunRequest) -> RunResult:
        nonlocal invocations
        invocations += 1
        assert CHAPTER in request.history[-1].text
        assert "Введение" in request.history[-1].text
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
    await db_session.execute(update(Proposal).where(Proposal.id == lost).values(created_at=old))
    await db_session.execute(
        update(Proposal).where(Proposal.id == stopped).values(status="running", started_at=old)
    )
    await db_session.commit()
    requeued: list[UUID] = []

    async def enqueue(proposal_id: UUID) -> None:
        requeued.append(proposal_id)

    await runner.sweep(app.dependency_overrides[get_db_sessionmaker](), events, enqueue)
    assert requeued == [lost]
    response = await user_client.get(f"{url}/{stopped}")
    assert response.json()["status"] == "failed"
    assert response.json()["error"] == runner.INTERRUPTED_MESSAGE
    assert await db_session.scalar(select(Proposal.snapshot).where(Proposal.id == stopped)) is None
