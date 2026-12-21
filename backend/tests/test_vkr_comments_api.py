"""HTTP-контракт замечаний, границы доступа и перенос формулировок."""

import asyncio
from uuid import uuid4

import pytest
from fastapi import FastAPI

from app.modules.builds.compiler import CompilerClient
from app.modules.builds.dependencies import get_api_compiler
from tests.fake_compiler import FakeCompiler
from tests.helpers import signed_up_client
from tests.test_bearer_auth import issue_token
from tests.test_vkr_submissions import Scenario, build, submit
from tests.test_vkr_submissions import scenario as scenario


async def test_comments_permissions_and_replies(live_app: FastAPI, scenario: Scenario) -> None:
    owner, teacher = scenario.owner, scenario.teacher
    sid = await submit(live_app, scenario, FakeCompiler().client())
    url = f"{scenario.project}/vkr/comments"
    link = {"link_id": scenario.link}
    submission = (await teacher.get(f"{scenario.submissions}/{sid}")).json()
    chapter = submission["outline"]["sections"][0]["section_id"]
    payload = {
        **link,
        "submission_id": sid,
        "text": "Поясните",
        "target": {"kind": "chapter", "section_id": chapter},
    }
    assert (await owner.post(url, json=payload)).status_code == 404
    assert (await teacher.post(url, json={**payload, "link_id": str(uuid4())})).status_code == 404
    assert (
        await teacher.post(url, json={**payload, "submission_id": str(uuid4())})
    ).status_code == 404
    created = await teacher.post(url, json=payload)
    assert created.status_code == 201, created.text
    assert created.json()["section_id"] == chapter
    item = f"{url}/{created.json()['id']}"
    other = await teacher.post(url, json={**payload, "target": {"kind": "work"}})
    first = (await owner.get(url, params={"limit": 1})).json()
    assert first["has_more"] and first["items"][0]["id"] == other.json()["id"]
    rest = (await teacher.get(url, params={"before": other.json()["id"]})).json()
    assert not rest["has_more"] and rest["items"][0]["id"] == created.json()["id"]
    async with signed_up_client(live_app, "unrelated") as outsider:
        for path in (url, item):
            assert (await outsider.get(path)).status_code == 404
        assert (await outsider.post(f"{item}/replies", json={"text": "Ответ"})).status_code == 404
    bearer = {"Authorization": f"Bearer {(await issue_token(owner))['token']}"}
    for path in (url, item):
        response = await owner.get(path, headers=bearer)
        assert (
            response.status_code == 200 and response.headers["cache-control"] == "private, no-store"
        )
    teacher_token = {"Authorization": f"Bearer {(await issue_token(teacher))['token']}"}
    assert (await teacher.get(item, headers=teacher_token)).status_code == 403
    reply, status = f"{item}/replies", f"{item}/status"
    assert (await owner.post(reply, json={"text": "Ответ"}, headers=bearer)).status_code == 403
    assert (await owner.put(status, json={"status": "closed"})).status_code == 403
    assert (await teacher.put(status, json={**link, "status": "fixed"})).status_code == 403
    assert (await owner.post(reply, json={"text": "Уточните"})).status_code == 201
    result = await teacher.post(reply, json={**link, "text": "Последний абзац"})
    assert [r["by_supervisor"] for r in result.json()["replies"]] == [False, True]
    assert (await owner.put(status, json={"status": "fixed"})).json()["status"] == "fixed"
    assert (await teacher.put(status, json={**link, "status": "closed"})).json()[
        "status"
    ] == "closed"
    assert (await owner.put(status, json={"status": "fixed"})).status_code == 409
    assert (await teacher.put(status, json={**link, "status": "open"})).json()["status"] == "open"
    assert (
        await owner.delete(f"{scenario.project}/vkr/supervisor/{scenario.link}")
    ).status_code == 204
    assert (await teacher.get(item)).status_code == 404
    assert (await teacher.post(reply, json={**link, "text": "Ответ"})).status_code == 404
    assert len((await owner.get(item)).json()["replies"]) == 2


async def test_comment_on_slide(live_app: FastAPI, scenario: Scenario) -> None:
    owner, teacher = scenario.owner, scenario.teacher
    fake = FakeCompiler()
    note = await build(live_app, scenario, fake.client())
    defense = await owner.post(f"{scenario.project}/vkr/defense", json={})
    path = defense.json()["slide_content"]
    await scenario.write(r"\begin{frame}Tezis\end{frame}", path)
    slides = await build(live_app, scenario, fake.client(), "slides")
    sent = await owner.post(
        scenario.submissions,
        json={**scenario.payload(str(note.id)), "slides_build_id": str(slides.id)},
    )
    assert sent.status_code == 201, sent.text
    fake.synctex_answers["edit"] = {"source": {"path": path, "line": 1}}
    live_app.dependency_overrides[get_api_compiler] = fake.client
    url = f"{scenario.project}/vkr/comments"
    point = {"kind": "slide", "page": 1, "x": 5, "y": 8, "quote": "Tezis"}
    data = {
        "submission_id": sent.json()["id"],
        "link_id": scenario.link,
        "text": "Правка",
        "target": point,
        "suggestion": "Тезис",
    }
    assert (
        await teacher.post(url, json={**data, "target": {**point, "page": 2}})
    ).status_code == 422
    created = await teacher.post(url, json=data)
    assert created.status_code == 201, created.text
    item = f"{url}/{created.json()['id']}"
    detail = (await owner.get(item)).json()
    assert detail["can_apply"] and detail["draft"]["path"] == path
    action = {"confirm": True, "version": detail["draft"]["version"]}
    apply = f"{item}/apply"
    assert (await teacher.post(apply, json=action)).status_code == 404
    assert (await owner.post(apply, json={**action, "confirm": False})).status_code == 422
    await scenario.write("Tezis Tezis", path)
    ambiguous = (await owner.get(item)).json()
    assert ambiguous["draft"]["state"] == "ambiguous" and not ambiguous["can_apply"]
    assert (await owner.post(apply, json=action)).status_code == 409
    for value in ("TezisLonger", "Другой текст", "Tezis Tezis"):
        await scenario.write(value, path)
        current_file = await owner.get(f"{scenario.project}/files/{path}")
        version = int(current_file.headers["etag"].strip('"'))
        refused = await owner.post(apply, json={"confirm": True, "version": version})
        assert refused.status_code == 409, refused.text
        assert (await owner.get(f"{scenario.project}/files/{path}")).text == value
    await scenario.write("Tezis", path)
    action["version"] = (await owner.get(item)).json()["draft"]["version"]
    saved, repeated = await asyncio.gather(
        owner.post(apply, json=action), owner.post(apply, json=action)
    )
    assert repeated.status_code == 200 and saved.json() == repeated.json()
    assert saved.status_code == 200, saved.text
    assert (await owner.post(apply, json=action)).json() == saved.json()
    assert (await owner.get(f"{scenario.project}/files/{path}")).text == "Тезис"
    assert (await teacher.get(item)).json()["submitted"]["state"] == "unchanged"


@pytest.mark.compiler
async def test_real_comment_follows_paragraph(
    live_app: FastAPI, scenario: Scenario, compiler: CompilerClient
) -> None:
    text = "\\chapter{First}\nAn ORIGINALWORD is here.\n\n"
    await scenario.write(text)
    built = await build(live_app, scenario, compiler)
    assert built.synctex_sha256
    sent = await scenario.owner.post(scenario.submissions, json=scenario.payload(str(built.id)))
    assert sent.status_code == 201, sent.text
    synctex = await live_app.state.storage.get(built.synctex_sha256)
    boxes = await compiler.synctex_view(synctex, path="chapters/intro.tex", line=2)
    point = boxes.boxes[0]
    await scenario.write("% shifted\n" + text)
    url = f"{scenario.project}/vkr/comments"
    response = await scenario.teacher.post(
        url,
        json={
            "link_id": scenario.link,
            "submission_id": sent.json()["id"],
            "text": "Уточнить",
            "target": {
                "kind": "pdf",
                "page": point.page,
                "x": point.x + point.width / 2,
                "y": point.y + point.height / 2,
                "quote": "ORIGINALWORD",
            },
            "suggestion": "REVISEDWORD",
        },
    )
    assert response.status_code == 201, response.text
    detail = (await scenario.owner.get(f"{url}/{response.json()['id']}")).json()
    assert detail["submitted"]["line"] == 2, detail
    assert detail["can_apply"] and detail["draft"]["line"] == 3
