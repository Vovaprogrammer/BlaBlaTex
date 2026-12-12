"""Счётчики проверки ВКР, доступ и личный поток сигналов."""

import asyncio

from fastapi import FastAPI
from httpx import AsyncClient

from app.core.events import EventBus
from tests.fake_compiler import FakeCompiler
from tests.helpers import signed_up_client
from tests.sse_client import open_stream
from tests.test_bearer_auth import issue_token
from tests.test_events_api import as_user
from tests.test_vkr_submissions import Scenario, bind, build, submit
from tests.test_vkr_submissions import scenario as scenario
from tests.test_vkr_supervision import CARDS

EVENTS = "/api/v1/vkr/activity/events"


async def test_activity_counts_and_concurrent_read(live_app: FastAPI, scenario: Scenario) -> None:
    owner, teacher = scenario.owner, scenario.teacher
    url = f"{scenario.project}/vkr/activity"
    link = {"link_id": scenario.link}

    async def counts(client: AsyncClient, *expected: int) -> str | None:
        response = await client.get(url)
        assert (
            response.status_code == 200 and response.headers["cache-control"] == "private, no-store"
        )
        activity = response.json()
        assert tuple(activity[key] for key in ("submissions", "comments", "statuses")) == expected
        assert (activity["cursor"] is not None) == bool(sum(expected))
        return activity["cursor"]

    await counts(owner, 0, 0, 0)
    fake = FakeCompiler().client()
    built = await build(live_app, scenario, fake)
    payload = scenario.payload(str(built.id))
    submitted = await owner.post(scenario.submissions, json=payload)
    assert submitted.status_code == 201, submitted.text
    assert (await owner.post(scenario.submissions, json=payload)).status_code == 200
    sid = submitted.json()["id"]
    section = submitted.json()["outline"]["sections"][0]["section_id"]

    teacher_cursor = await counts(teacher, 1, 0, 0)
    cards = (await teacher.get(CARDS)).json()["items"]
    assert cards[0]["activity"] == (await teacher.get(url)).json()
    await counts(owner, 0, 0, 0)

    comment = await teacher.post(
        f"{scenario.project}/vkr/comments",
        json={**link, "submission_id": sid, "text": "Уточните", "target": {"kind": "work"}},
    )
    assert comment.status_code == 201, comment.text
    item = f"{scenario.project}/vkr/comments/{comment.json()['id']}"
    owner_cursor = await counts(owner, 0, 1, 0)
    assert (await teacher.put(f"{url}/read", json={"through": owner_cursor})).status_code == 204
    assert (await counts(teacher, 1, 0, 0)) == teacher_cursor
    assert (await owner.post(f"{item}/replies", json={"text": "Поясните"})).status_code == 201
    assert (await owner.put(f"{item}/status", json={"status": "fixed"})).status_code == 200
    reply, response = await asyncio.gather(
        teacher.post(f"{item}/replies", json={**link, "text": "Последний абзац"}),
        owner.put(f"{url}/read", json={"through": owner_cursor}),
    )
    assert reply.status_code == 201 and response.status_code == 204
    assert (await owner.put(f"{url}/read", json={"through": owner_cursor})).status_code == 204
    await counts(owner, 0, 1, 0)
    assert (await teacher.put(f"{url}/read", json={"through": teacher_cursor})).status_code == 204
    await counts(teacher, 0, 1, 1)

    for path, data in (
        (f"{item}/status", {**link, "status": "closed"}),
        (f"{item}/status", {**link, "status": "open"}),
        (f"{scenario.submissions}/{sid}/chapters/{section}/ok", link),
        (f"{scenario.submissions}/{sid}/review", {**link, "decision": "accepted"}),
    ):
        for _attempt in range(2):
            assert (await teacher.put(path, json=data)).status_code == 200
    cursor = await counts(owner, 0, 1, 4)
    assert (await owner.put(f"{url}/read", json={"through": cursor})).status_code == 204
    await counts(owner, 0, 0, 0)


async def test_activity_access_and_rebinding(live_app: FastAPI, scenario: Scenario) -> None:
    owner, teacher = scenario.owner, scenario.teacher
    url = f"{scenario.project}/vkr/activity"
    fake = FakeCompiler().client()
    sid = await submit(live_app, scenario, fake)
    cursor = (await teacher.get(url)).json()["cursor"]
    result = await teacher.post(
        f"{scenario.project}/vkr/comments",
        json={
            "link_id": scenario.link,
            "submission_id": sid,
            "text": "Уточните",
            "target": {"kind": "work"},
        },
    )
    assert result.status_code == 201
    async with signed_up_client(live_app, "activity-outsider") as outsider:
        assert (await outsider.get(url)).status_code == 404
        assert (await outsider.put(f"{url}/read", json={"through": cursor})).status_code == 404
    bearer = {"Authorization": f"Bearer {(await issue_token(owner))['token']}"}
    assert (await owner.get(url, headers=bearer)).status_code == 403
    assert (await owner.get(EVENTS, headers=bearer)).status_code == 403
    assert (
        await owner.delete(f"{scenario.project}/vkr/supervisor/{scenario.link}")
    ).status_code == 204
    assert (await teacher.get(url)).status_code == 404
    assert (await teacher.put(f"{url}/read", json={"through": cursor})).status_code == 404
    assert (await teacher.get(CARDS)).json()["items"] == []
    assert (await owner.get(url)).json()["comments"] == 1

    code = (await teacher.get("/api/v1/supervision/profile")).json()["code"]
    link = await bind(owner, scenario.project, code)
    assert (await teacher.get(url)).json()["cursor"] is None
    await submit(live_app, Scenario(owner, teacher, scenario.project, link), fake)
    assert (await teacher.put(f"{url}/read", json={"through": cursor})).status_code == 204
    assert (await teacher.get(url)).json()["submissions"] == 1


async def test_activity_sse_is_personal(
    live_app: FastAPI, scenario: Scenario, event_bus: EventBus
) -> None:
    live_app.state.activity_events = event_bus
    owner, teacher = scenario.owner, scenario.teacher
    teacher_id = (await teacher.get("/api/v1/auth/me")).json()["user"]["id"]
    assert (await teacher.get(EVENTS, headers={"Last-Event-ID": "invalid"})).status_code == 422
    async with open_stream(live_app, EVENTS, as_user(teacher)) as stream:
        await submit(live_app, scenario, FakeCompiler().client())
        received = await stream.next_event()
    assert stream.status == 200
    assert received.event == "vkr.activity.updated" and received.data == {}
    keys = [key async for key in event_bus.redis.scan_iter(match=f"{event_bus.prefix}:*")]
    assert keys == [f"{event_bus.prefix}:{teacher_id}"]
    async with open_stream(live_app, EVENTS, as_user(owner, **{"last-event-id": "0-0"})) as stream:
        reviewed = await teacher.get(scenario.submissions)
        sid = reviewed.json()["items"][0]["id"]
        assert (
            await teacher.put(
                f"{scenario.submissions}/{sid}/review",
                json={"link_id": scenario.link, "decision": "accepted"},
            )
        ).status_code == 200
        assert (await stream.next_event()).event == "vkr.activity.updated"
