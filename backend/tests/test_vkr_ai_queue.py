"""Доставка, общая очередь и повторная проверка бюджета."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select

from app.core.config import Settings
from app.core.events import EventType
from app.modules.agent.contract import RunResult
from app.modules.vkr_ai import queue, runner, tasks
from app.modules.vkr_ai.models import ActiveRun, Job
from app.modules.vkr_proposals import tasks as proposals
from tests.fake_events import FakeEvents
from tests.test_vkr_proposals import live_project_url as live_project_url
from tests.test_vkr_proposals import model_result


async def test_fifo_and_meter_once(
    live_app: FastAPI,
    live_client: AsyncClient,
    live_project_url: str,
    db_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sessions = live_app.state.db_sessionmaker
    user_id = UUID((await live_client.get("/api/v1/auth/me")).json()["user"]["id"])
    pid = UUID(live_project_url.split("/")[-1])
    settings = db_settings.model_copy(update={"vkr_ai_max_tokens": 17, "llm_daily_token_limit": 2})
    events = FakeEvents()
    calls = []

    async def compute(request: runner.Request) -> RunResult:
        calls.append(request)
        return model_result()

    monkeypatch.setitem(runner.HANDLERS, "chapter_summary", compute)
    first, second = [
        Job(project_id=pid, user_id=user_id, kind="chapter_summary", payload={}, revision=str(i))
        for i in range(2)
    ]
    async with sessions() as session:
        session.add(first)
        await session.flush()
        session.add(second)
        await session.commit()
    url = f"{live_project_url}/vkr/proposals"
    proposal = (await live_client.post(url, json={"text": "Исправь фразу."})).json()
    assert proposal["queue_position"] == 3
    await runner.execute(second.id, sessions, events, settings)
    assert not calls
    await asyncio.gather(*(runner.execute(first.id, sessions, events, settings) for _ in range(2)))
    assert len(calls) == 1 and calls[0].max_tokens == 17
    assert events.types == [EventType.VKR_AI_UPDATED] * 2
    assert all(event.project_id == user_id for event in events.published)
    await runner.execute(second.id, sessions, events, settings)
    assert len(calls) == 1
    assert (await live_client.get("/api/v1/usage")).json()["tokens_used"] == 2
    async with sessions() as session:
        assert await session.scalar(select(Job.status).where(Job.id == second.id)) == "failed"
        assert await session.scalar(select(Job.payload).where(Job.id == first.id)) is None
        assert await queue.positions(session, user_id) == {UUID(proposal["id"]): 1}
    sent = []

    async def send(key: UUID) -> None:
        sent.append(key)

    monkeypatch.setattr(proposals, "enqueue_proposal", send)
    await tasks.wake_next(sessions, user_id)
    assert sent == [UUID(proposal["id"])]


async def test_recover_lost_and_interrupted(
    live_app: FastAPI,
    live_client: AsyncClient,
    live_project_url: str,
) -> None:
    sessions = live_app.state.db_sessionmaker
    uid = UUID((await live_client.get("/api/v1/auth/me")).json()["user"]["id"])
    pid = UUID(live_project_url.split("/")[-1])
    old = datetime.now(UTC) - timedelta(hours=1)
    lost, stopped = [
        Job(
            project_id=pid,
            user_id=uid,
            kind="content_review",
            payload={},
            revision=status,
            status=status,
            started_at=old,
            last_enqueued_at=old,
        )
        for status in ("queued", "running")
    ]
    async with sessions() as session:
        session.add_all([lost, stopped])
        await session.flush()
        queue.reserve(session, uid, stopped.id, old)
        await session.commit()
    sent = []

    async def send(key: UUID) -> None:
        sent.append(key)

    for _ in range(2):
        await runner.sweep(sessions, FakeEvents(), send)
    assert sent == [lost.id]
    async with sessions() as session:
        assert await session.scalar(select(Job.status).where(Job.id == stopped.id)) == "failed"
        assert await session.scalar(select(Job.payload).where(Job.id == stopped.id)) is None
        assert await session.get(ActiveRun, uid) is None
