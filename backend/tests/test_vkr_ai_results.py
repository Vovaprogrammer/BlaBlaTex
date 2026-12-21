"""Запросы к снимкам ВКР и квота инициатора на настоящем Postgres."""

import asyncio
import json
from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession
from taskiq.exceptions import SendTaskError

from app.core.config import Settings
from app.modules.agent.contract import RunResult
from app.modules.auth import service as auth
from app.modules.auth.models import User
from app.modules.llm import service as llm
from app.modules.llm.models import Usage
from app.modules.projects import history
from app.modules.projects import service as projects
from app.modules.vkr_ai import inputs, runner
from app.modules.vkr_ai.models import ActiveRun, Job
from app.modules.vkr_ai.router import get_enqueue
from app.modules.vkr_ai.schemas import VkrAiRequest
from tests.fake_compiler import FakeCompiler
from tests.fake_events import FakeEvents
from tests.test_bearer_auth import issue_token
from tests.test_vkr_proposals import model_result
from tests.test_vkr_submissions import Scenario, submit
from tests.test_vkr_submissions import scenario as scenario
from tests.test_vkr_supervision import new_project


@pytest.fixture
async def jobs(
    live_app: FastAPI, scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[list[UUID]]:
    sent = []

    async def enqueue(job_id: UUID) -> None:
        sent.append(job_id)

    async def compute(request: runner.Request) -> RunResult:
        return model_result(json.dumps(request.payload, ensure_ascii=False))

    for kind in ("changes_summary", "chapter_summary", "content_review"):
        monkeypatch.setitem(runner.HANDLERS, kind, compute)
    live_app.dependency_overrides[get_enqueue] = lambda: enqueue
    ids = [
        UUID((await client.get("/api/v1/auth/me")).json()["user"]["id"])
        for client in (scenario.teacher, scenario.owner)
    ]
    yield sent
    async with live_app.state.db_sessionmaker() as session:
        await session.execute(delete(Usage).where(Usage.user_id.in_(ids)))
        await session.commit()


async def usage(client: AsyncClient) -> int:
    return (await client.get("/api/v1/usage")).json()["tokens_used"]


async def test_supervisor_pays_once_for_frozen_diff(
    live_app: FastAPI,
    scenario: Scenario,
    jobs: list[UUID],
) -> None:
    owner, teacher = scenario.owner, scenario.teacher
    url = f"{scenario.project}/vkr/ai/jobs"
    compiler = FakeCompiler().client()
    first = await submit(live_app, scenario, compiler)
    await scenario.write("\\chapter{First}\nReplacement.\n")
    second = await submit(live_app, scenario, compiler)
    pair = {"from_submission_id": first, "to_submission_id": second}
    comparison = await teacher.post(f"{scenario.project}/vkr/comparisons", json=pair)
    data = {"kind": "changes_summary", "comparison_id": comparison.json()["id"]}
    await scenario.write("\\chapter{First}\nPrivate draft.\n")
    live_app.state.settings.llm_daily_token_limit = 2
    requests = await asyncio.gather(*(teacher.post(url, json=data) for _ in range(2)))
    assert all(r.status_code == 202 for r in requests), requests[0].text
    assert len(jobs) == 1
    assert all(r.json()["id"] == str(jobs[0]) for r in requests)
    assert requests[0].json()["queue_position"] == 1
    detail = f"{url}/{jobs[0]}"
    assert (await owner.get(detail)).status_code == 404
    assert (await teacher.post(url, json={"kind": "content_review"})).status_code == 404
    assert (
        await teacher.post(url, json={**data, "comparison_id": str(uuid4())})
    ).status_code == 404
    await runner.execute(
        jobs[0], live_app.state.db_sessionmaker, FakeEvents(), live_app.state.settings
    )
    result = await teacher.get(detail)
    assert result.headers["cache-control"] == "private, no-store"
    assert result.json()["status"] == "done"
    assert "Replacement" in result.json()["result"]
    assert "Private draft" not in result.json()["result"]
    cached = await teacher.post(url, json=data)
    assert cached.status_code == 200 and cached.json() == result.json()
    assert await usage(teacher) == 2 and await usage(owner) == 0
    reverse = await teacher.post(
        f"{scenario.project}/vkr/comparisons",
        json={"from_submission_id": second, "to_submission_id": first},
    )
    blocked = await teacher.post(url, json={**data, "comparison_id": reverse.json()["id"]})
    assert blocked.status_code == 429 and blocked.json()["error"]["code"] == "quota_exceeded"
    assert len(jobs) == 1
    own = await owner.post(url, json=data)
    assert own.status_code == 202 and own.json()["id"] != str(jobs[0])
    assert (
        await owner.delete(f"{scenario.project}/vkr/supervisor/{scenario.link}")
    ).status_code == 204
    assert (await teacher.get(detail)).status_code == 404
    assert (await teacher.post(url, json=data)).status_code == 404
    async with live_app.state.db_sessionmaker() as session:
        assert await session.get(Job, jobs[0]) is None


async def test_draft_revision_and_assignment(
    live_app: FastAPI,
    scenario: Scenario,
    jobs: list[UUID],
) -> None:
    owner = scenario.owner
    url = f"{scenario.project}/vkr/ai/jobs"

    async def chapter() -> dict[str, str]:
        tree = (await owner.get(f"{scenario.project}/vkr/outline")).json()
        return {"kind": "chapter_summary", "section_id": tree["sections"][0]["section_id"]}

    data = await chapter()
    response = await owner.post(url, json=data)
    assert response.status_code == 202, response.text
    bearer = {"Authorization": f"Bearer {(await issue_token(owner))['token']}"}
    assert (await owner.get(f"{url}/{jobs[0]}", headers=bearer)).status_code == 403
    assert (await owner.post(url, json={**data, "revision": "forged"})).status_code == 422
    await scenario.write("\\chapter{First}\nChanged draft.\n")
    await runner.execute(
        jobs[0], live_app.state.db_sessionmaker, FakeEvents(), live_app.state.settings
    )
    saved = (await owner.get(f"{url}/{jobs[0]}")).json()
    assert "Original paragraph" in saved["result"] and "Changed draft" not in saved["result"]
    assert (await owner.post(url, json=data)).status_code == 404
    changed = await owner.post(url, json=await chapter())
    assert changed.status_code == 202 and changed.json()["revision"] != saved["revision"]
    await runner.execute(
        jobs[1], live_app.state.db_sessionmaker, FakeEvents(), live_app.state.settings
    )
    assert (await owner.post(url, json=await chapter())).status_code == 200
    # Правка соседней главы меняет ID раздела в карте, но вход выбранной главы тот же.
    await scenario.write("\\chapter{First}\nChanged draft.\n\\chapter{Next}\nOther text.\n")
    cached = await owner.post(url, json=await chapter())
    assert cached.status_code == 200 and cached.json()["id"] == str(jobs[1])
    await scenario.write("\\chapter{Earlier}\nPreface.\n\\chapter{First}\nChanged draft.\n")
    tree = (await owner.get(f"{scenario.project}/vkr/outline")).json()
    shifted = {"kind": "chapter_summary", "section_id": tree["sections"][1]["section_id"]}
    cached = await owner.post(url, json=shifted)
    assert cached.status_code == 200 and cached.json()["id"] == str(jobs[1])
    assert await usage(owner) == 4
    await scenario.write(
        "\\chapter{First}\n\\section{Введение}\nЦель исследования.\n"
        "\\section{Заключение}\nПолученный результат.\n"
    )
    review = {"kind": "content_review"}
    before = await owner.post(url, json=review)
    assert before.status_code == 202
    patch = await owner.patch(
        f"{scenario.project}/vkr", json={"assignment": {"initial_data": "Новая цель"}}
    )
    assert patch.status_code == 200, patch.text
    after = await owner.post(url, json=review)
    assert after.status_code == 202 and after.json()["revision"] != before.json()["revision"]
    assert after.json()["queue_position"] == 2
    assert len(jobs) == 4
    await runner.execute(
        jobs[2], live_app.state.db_sessionmaker, FakeEvents(), live_app.state.settings
    )
    await runner.execute(
        jobs[3], live_app.state.db_sessionmaker, FakeEvents(), live_app.state.settings
    )
    cached = await owner.post(url, json=review)
    assert cached.status_code == 200 and "Новая цель" in cached.json()["result"]
    sections = json.loads(cached.json()["result"])["sections"]
    assert len(sections) == 2
    assert sections[0]["fragments"][0]["text"].endswith("Цель исследования.")
    assert sections[1]["fragments"][0]["text"].endswith("Полученный результат.")
    assert await usage(owner) == 8


async def test_unavailable_action_and_retry(
    live_app: FastAPI,
    scenario: Scenario,
    jobs: list[UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = scenario.owner
    url = f"{scenario.project}/vkr/ai/jobs"
    data = {"kind": "content_review"}
    with monkeypatch.context() as patch:
        patch.delitem(runner.HANDLERS, "content_review")
        assert (await owner.post(url, json=data)).status_code == 501

    async def broken(job_id: UUID) -> None:
        raise SendTaskError

    with monkeypatch.context() as patch:
        patch.setitem(live_app.dependency_overrides, get_enqueue, lambda: broken)
        assert (await owner.post(url, json=data)).status_code == 500
    assert not jobs and await usage(owner) == 0
    assert (await owner.post(url, json=data)).status_code == 202

    async def fail(request: runner.Request) -> RunResult:
        raise RuntimeError("Внутренние данные")

    with monkeypatch.context() as patch:
        patch.setitem(runner.HANDLERS, "content_review", fail)
        await runner.execute(
            jobs[0], live_app.state.db_sessionmaker, FakeEvents(), live_app.state.settings
        )
    failed = (await owner.get(f"{url}/{jobs[0]}")).json()
    assert failed["status"] == "failed" and failed["error"] == runner.FAILED
    assert (await owner.post(url, json=data)).status_code == 202
    assert len(jobs) == 2


async def test_personal_key_is_not_billed(
    live_app: FastAPI,
    scenario: Scenario,
    jobs: list[UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = iter([SecretStr("test"), SecretStr("test")])

    async def personal(
        session: AsyncSession, user_id: UUID, settings: Settings
    ) -> SecretStr | None:
        return next(keys, None)

    async def compute(request: runner.Request) -> RunResult:
        assert request.user_key is not None
        return model_result()

    monkeypatch.setattr(llm, "usable_key", personal)
    monkeypatch.setitem(runner.HANDLERS, "content_review", compute)
    url = f"{scenario.project}/vkr/ai/jobs"
    response = await scenario.owner.post(url, json={"kind": "content_review"})
    assert response.status_code == 202
    await runner.execute(
        jobs[0], live_app.state.db_sessionmaker, FakeEvents(), live_app.state.settings
    )
    assert (await scenario.owner.get(f"{url}/{jobs[0]}")).json()["status"] == "done"
    assert await usage(scenario.owner) == 0


async def test_unlink_holds_queue_until_handler_stops(
    live_app: FastAPI,
    scenario: Scenario,
    jobs: list[UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sessions = live_app.state.db_sessionmaker
    settings = live_app.state.settings
    settings.llm_daily_token_limit = 2
    teacher_id = UUID((await scenario.teacher.get("/api/v1/auth/me")).json()["user"]["id"])
    sid = await submit(live_app, scenario, FakeCompiler().client())
    comparison = await scenario.teacher.post(
        f"{scenario.project}/vkr/comparisons",
        json={"from_submission_id": sid, "to_submission_id": sid},
    )
    assert comparison.status_code == 200, comparison.text
    url = f"{scenario.project}/vkr/ai/jobs"
    response = await scenario.teacher.post(
        url, json={"kind": "changes_summary", "comparison_id": comparison.json()["id"]}
    )
    assert response.status_code == 202, response.text
    other = await new_project(scenario.teacher, "Отдельный проект")
    queued = await scenario.teacher.post(
        f"/api/v1/projects/{other}/vkr/ai/jobs", json={"kind": "content_review"}
    )
    assert queued.status_code == 202, queued.text
    started, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def compute(request: runner.Request) -> RunResult:
        started.set()
        try:
            await asyncio.Future[None]()
        except asyncio.CancelledError:
            cancelled.set()
            await release.wait()
        return model_result()

    monkeypatch.setitem(runner.HANDLERS, "changes_summary", compute)
    monkeypatch.setattr(runner, "STATE_POLL_S", 0.02)
    events = FakeEvents()
    running = asyncio.create_task(runner.execute(jobs[0], sessions, events, settings))
    try:
        await asyncio.wait_for(started.wait(), 3)
        assert (
            await scenario.owner.delete(f"{scenario.project}/vkr/supervisor/{scenario.link}")
        ).status_code == 204
        await asyncio.wait_for(cancelled.wait(), 3)
        assert (await scenario.teacher.get(f"{url}/{jobs[0]}")).status_code == 404
        async with sessions() as session:
            assert await session.get(Job, jobs[0]) is None
            assert await session.get(ActiveRun, teacher_id) is not None
        assert await runner.execute(jobs[1], sessions, events, settings) is None
    finally:
        release.set()
        await asyncio.wait_for(running, 3)
    assert await usage(scenario.teacher) == 2
    await runner.execute(jobs[1], sessions, events, settings)
    async with sessions() as session:
        assert await session.get(ActiveRun, teacher_id) is None
        waiting = await session.get(Job, jobs[1])
        assert waiting is not None and waiting.status == "failed"
        assert "лимит" in (waiting.error or "").lower()


async def test_request_overlapping_account_deletion(
    live_app: FastAPI,
    scenario: Scenario,
    jobs: list[UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sessions = live_app.state.db_sessionmaker
    user_id = UUID((await scenario.owner.get("/api/v1/auth/me")).json()["user"]["id"])
    input_ready, continue_request, request_waits = asyncio.Event(), asyncio.Event(), asyncio.Event()
    prepare = inputs.prepare
    lock_project = projects.lock_snapshot_revision

    async def paused_prepare(
        session: AsyncSession, pid: UUID, user: User, data: VkrAiRequest
    ) -> inputs.Payload:
        payload = await prepare(session, pid, user, data)
        input_ready.set()
        await continue_request.wait()
        return payload

    async def observed_lock(session: AsyncSession, project_id: UUID) -> int:
        if input_ready.is_set():
            request_waits.set()
        return await lock_project(session, project_id)

    monkeypatch.setattr(inputs, "prepare", paused_prepare)
    monkeypatch.setattr(projects, "lock_snapshot_revision", observed_lock)
    async with asyncio.timeout(6), asyncio.TaskGroup() as tasks:
        requested = tasks.create_task(
            scenario.owner.post(f"{scenario.project}/vkr/ai/jobs", json={"kind": "content_review"})
        )
        await input_ready.wait()
        async with sessions() as deletion:
            await history.lock_owner_projects(deletion, user_id)
            continue_request.set()
            await request_waits.wait()
            await auth.delete_user(deletion, user_id)
            await deletion.commit()
    assert requested.result().status_code == 404
    assert not jobs
