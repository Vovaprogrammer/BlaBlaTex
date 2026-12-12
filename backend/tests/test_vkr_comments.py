"""Замечания на зафиксированных входах отправки."""

from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app.modules.auth.models import User
from app.modules.vkr_comments import service
from app.modules.vkr_comments.anchors import locate, unique_offset
from app.modules.vkr_comments.schemas import Anchor, CreateComment, Fragment, PdfPoint
from tests.fake_compiler import SYNCTEX, FakeCompiler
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
        )
        anchor = Anchor.model_validate(row.anchor)
        assert fake.synctex_requests[0].synctex == SYNCTEX
        assert anchor.target == data.target
        if mapped:
            assert anchor.section_id and anchor.fragment and anchor.fragment.phrase == "Original"
        else:
            assert anchor.fragment is None
