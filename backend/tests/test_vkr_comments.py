"""Замечания на зафиксированных входах отправки."""

from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app.core.errors import AppError, ErrorCode
from app.modules.auth.models import User
from app.modules.vkr_comments import service, views
from app.modules.vkr_comments.anchors import locate, unique_offset
from app.modules.vkr_comments.models import Comment, Reply
from app.modules.vkr_comments.schemas import (
    AddReply,
    Anchor,
    ApplySuggestion,
    CreateComment,
    Fragment,
    PdfPoint,
    SetStatus,
)
from tests.fake_compiler import SYNCTEX, FakeCompiler
from tests.fake_events import FakeEvents
from tests.helpers import PASSWORD
from tests.test_vkr_submissions import Scenario, submit
from tests.test_vkr_submissions import scenario as scenario


async def user_id(client: AsyncClient) -> UUID:
    return UUID((await client.get("/api/v1/auth/me")).json()["user"]["id"])


def test_relocation() -> None:
    fragment = Fragment(
        path="a.tex", file_id=uuid4(), version=1, line=1, phrase="текст", unique=True
    )
    moved = locate(fragment, "b.tex", 2, "заголовок\nтекст")
    assert (moved.path, moved.line, moved.state) == ("b.tex", 2, "moved")
    assert locate(fragment, "a.tex", 2, "текст текст").state == "ambiguous"
    assert locate(fragment, "a.tex", 2, "").state == "changed"
    assert unique_offset("ааа", "аа") is None
    fragment.unique = False
    assert locate(fragment, "a.tex", 2, "текст").state == "ambiguous"


@pytest.mark.parametrize("mapped", [True, False])
async def test_frozen_anchor(live_app: FastAPI, scenario: Scenario, mapped: bool) -> None:
    fake = FakeCompiler()
    fake.synctex_answers["edit"] = {"source": {"path": "chapters/intro.tex", "line": 1}}
    sid = await submit(live_app, scenario, fake.client())
    await scenario.write("Уже другой черновик")
    if not mapped:
        fake.synctex_status = 500
    async with live_app.state.db_sessionmaker() as session:
        teacher = await session.get(User, await user_id(scenario.teacher))
        data = CreateComment(
            link_id=UUID(scenario.link),
            submission_id=UUID(sid),
            text="Уточните",
            target=PdfPoint(kind="figure", page=1, x=54, y=120, quote="Original"),
        )
        row = await service.create(
            session,
            UUID(scenario.project.split("/")[-1]),
            teacher,
            data,
            live_app.state.storage,
            fake.client(),
            live_app.state.activity_events,
        )
        anchor = Anchor.model_validate(row.anchor)
        assert fake.synctex_requests[0].synctex == SYNCTEX
        assert anchor.target == data.target
        if mapped:
            assert anchor.section_id and anchor.fragment and anchor.fragment.phrase == "Original"
        else:
            assert anchor.fragment is None


async def test_suggestion_and_review(live_app: FastAPI, scenario: Scenario) -> None:
    fake = FakeCompiler()
    fake.synctex_answers["edit"] = {"source": {"path": "chapters/intro.tex", "line": 1}}
    sid = await submit(live_app, scenario, fake.client())
    pid, link = UUID(scenario.project.split("/")[-1]), UUID(scenario.link)
    async with live_app.state.db_sessionmaker() as session:
        teacher = await session.get(User, await user_id(scenario.teacher))
        owner = await session.get(User, await user_id(scenario.owner))
        data = CreateComment(
            link_id=link,
            submission_id=UUID(sid),
            text="Уточните",
            suggestion="Updated",
            target=PdfPoint(kind="pdf", page=1, x=54, y=120, quote="Original"),
        )
        row = await service.create(
            session,
            pid,
            teacher,
            data,
            live_app.state.storage,
            fake.client(),
            live_app.state.activity_events,
        )
        cid = row.id
        events = FakeEvents()
        initial = await views.detail(session, pid, cid, owner)
        assert initial.can_apply and initial.draft and initial.draft.version
        await scenario.write("Вставка\nOriginal paragraph.")
        with pytest.raises(AppError) as error:
            await service.apply(
                session,
                pid,
                cid,
                owner,
                ApplySuggestion(version=initial.draft.version, confirm=True),
                events,
            )
        assert error.value.code == ErrorCode.REVIEW_CONFLICT
        await session.rollback()
        owner = await session.get(User, await user_id(scenario.owner))
        teacher = await session.get(User, await user_id(scenario.teacher))
        fresh = await views.detail(session, pid, cid, owner)
        assert fresh.draft and fresh.draft.state == "moved" and fresh.draft.version
        action = ApplySuggestion(version=fresh.draft.version, confirm=True)
        changes = await service.apply(session, pid, cid, owner, action, events)
        assert await service.apply(session, pid, cid, owner, action, events) == changes
        assert events.types == ["file.changed"]
        assert (
            await scenario.owner.get(f"{scenario.project}/files/chapters/intro.tex")
        ).text == "Вставка\nUpdated paragraph."
        assert not (await views.detail(session, pid, cid, owner)).can_apply
        await service.update(
            session, pid, cid, owner, SetStatus(status="fixed"), live_app.state.activity_events
        )
        check = await views.detail(session, pid, cid, teacher)
        assert check.draft is None and check.submitted.state == "unchanged"
        after = await submit(live_app, scenario, fake.client())
        reviewed = await views.detail(session, pid, cid, teacher)
        assert reviewed.submitted.state == "changed" and str(reviewed.latest_submission_id) == after
        assert reviewed.section_id == initial.section_id
        for status in ("closed", "open"):
            await service.update(
                session,
                pid,
                cid,
                teacher,
                SetStatus(link_id=link, status=status),
                live_app.state.activity_events,
            )
            assert (await views.detail(session, pid, cid, owner)).status == status


async def test_review_account_lifecycle(live_app: FastAPI, scenario: Scenario) -> None:
    sid = await submit(live_app, scenario, FakeCompiler().client())
    pid, link = UUID(scenario.project.split("/")[-1]), UUID(scenario.link)
    factory = live_app.state.db_sessionmaker
    async with factory() as session:
        teacher = await session.get(User, await user_id(scenario.teacher))
        owner = await session.get(User, await user_id(scenario.owner))
        data = CreateComment.model_validate(
            {"link_id": link, "submission_id": sid, "text": "Проверьте", "target": {"kind": "work"}}
        )
        row = await service.create(
            session,
            pid,
            teacher,
            data,
            live_app.state.storage,
            None,
            live_app.state.activity_events,
        )
        cid = row.id
        await service.update(
            session, pid, cid, owner, AddReply(text="Уточните"), live_app.state.activity_events
        )
        await service.update(
            session,
            pid,
            cid,
            teacher,
            AddReply(link_id=link, text="Заголовок"),
            live_app.state.activity_events,
        )
    deleted = await scenario.teacher.request(
        "DELETE", "/api/v1/account", json={"password": PASSWORD}
    )
    assert deleted.status_code == 204, deleted.text
    async with factory() as session:
        with pytest.raises(AppError) as error:
            await views.detail(session, pid, cid, teacher)
        assert error.value.status == 404
        result = await views.detail(session, pid, cid, owner)
        assert result.author_deleted
        assert [reply.author_deleted for reply in result.replies] == [False, True]
    deleted = await scenario.owner.request("DELETE", "/api/v1/account", json={"password": PASSWORD})
    assert deleted.status_code == 204, deleted.text
    async with factory() as session:
        assert await session.get(Comment, cid) is None
        for reply in result.replies:
            assert await session.get(Reply, reply.id) is None
