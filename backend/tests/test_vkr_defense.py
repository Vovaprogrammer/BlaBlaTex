"""Явное создание, редактирование и сборка материалов к защите ВКР."""

import asyncio
import io
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from pdfminer.high_level import extract_text
from pdfminer.pdfpage import PDFPage

from app.core.config import TEMPLATES_DIR
from app.modules.builds.compiler import CompilerClient
from app.modules.projects import service
from app.modules.projects.paths import (
    DEFENSE_PATHS,
    HANDOUT_PATH,
    SLIDE_CONTENT_PATH,
    SLIDES_PATH,
    SPEECH_PATH,
)
from app.modules.templates.registry import load_templates
from tests.build_worker import BuildWorker
from tests.fake_events import FakeEvents
from tests.helpers import CSRF, TEMPLATE_FIXTURES, SignUp
from tests.test_build_compiler import PIXEL_PNG, _document_pdf

PROJECTS = "/api/v1/projects"
FIGURE = "materials/рисунок 1.png"


async def make_thesis(app: FastAPI, client: AsyncClient) -> str:
    app.state.templates = {
        **load_templates(TEMPLATES_DIR),
        **load_templates(TEMPLATE_FIXTURES / "_b52"),
    }
    response = await client.post(
        PROJECTS,
        json={
            "title": "Синтетическая ВКР",
            "template_slug": "test-vkr-documents",
            "fields": {},
            "vkr": {
                "title": {"topic": "Тема защиты & иллюстрации"},
                "assignment": {"rows": [{"question": "Проверка расчётов"}]},
            },
        },
    )
    assert response.status_code == 201, response.text
    return f"{PROJECTS}/{response.json()['id']}"


@pytest.fixture
async def thesis(app: FastAPI, user_client: AsyncClient) -> str:
    return await make_thesis(app, user_client)


async def tree_paths(client: AsyncClient, project: str) -> set[str]:
    response = await client.get(f"{project}/tree")
    assert response.status_code == 200, response.text
    return {entry["path"] for entry in response.json()["items"]}


async def figure(client: AsyncClient, project: str) -> None:
    upload = await client.post(
        f"{project}/upload",
        data={"dir": "materials"},
        files={"files": ("рисунок 1.png", PIXEL_PNG)},
    )
    assert upload.status_code == 200, upload.text


async def test_defense_is_explicit_and_uses_existing_chapters_and_figure(
    user_client: AsyncClient, thesis: str, build_worker: BuildWorker, events: FakeEvents
) -> None:
    before = await tree_paths(user_client, thesis)
    assert not any(path.startswith("defense") for path in before)
    assert (await user_client.post(f"{thesis}/builds")).status_code == 202
    await build_worker.run()
    assert (await user_client.get(f"{thesis}/builds/latest")).json()["status"] == "ok"

    await figure(user_client, thesis)
    events.published.clear()
    response = await user_client.post(
        f"{thesis}/vkr/defense",
        json={
            "chapter_paths": ["chapters/second.tex", "chapters/first.tex"],
            "figure_paths": [FIGURE],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json() == {
        "slides": SLIDES_PATH,
        "handout": HANDOUT_PATH,
        "slide_content": SLIDE_CONTENT_PATH,
        "speech": SPEECH_PATH,
    }
    assert await tree_paths(user_client, thesis) == before | DEFENSE_PATHS | {
        "defense",
        "materials",
        FIGURE,
    }
    slides = await user_client.get(f"{thesis}/files/{SLIDES_PATH}")
    assert r"\usetheme{MTUCI}" in slides.text
    content = (await user_client.get(f"{thesis}/files/{SLIDE_CONTENT_PATH}")).text
    assert content.index("Вторая глава") < content.index("Первая глава")
    assert r"\bbtVkrTopic" in content
    assert r"\bbtVkrAssignmentRows" in content
    assert "\\includegraphics" in content and f"{{{FIGURE}}}" in content
    assert (await user_client.get(f"{thesis}/files/{quote(FIGURE)}")).content == PIXEL_PNG
    changes = [event.data.model_dump() for event in events.published]
    assert {change["author"] for change in changes} == {"template"}
    assert len({change["changeset_id"] for change in changes}) == 1
    assert DEFENSE_PATHS <= {change["path"] for change in changes}
    speech = (await user_client.get(f"{thesis}/vkr/defense/speech")).text
    assert "## Вторая глава" in speech and "Время:" in speech


async def test_retry_preserves_edits_and_recreates_only_missing_file(
    user_client: AsyncClient, thesis: str, events: FakeEvents
) -> None:
    endpoint = f"{thesis}/vkr/defense"
    initial = await user_client.post(endpoint)
    assert initial.status_code == 200, initial.text
    slides = f"{thesis}/files/{SLIDES_PATH}"
    speech = f"{thesis}/files/{SPEECH_PATH}"
    assert (await user_client.put(slides, content="Свои слайды")).status_code == 200
    edit = await user_client.put(speech, content="Свой доклад")
    assert edit.status_code == 200, edit.text
    events.published.clear()

    repeat = await user_client.post(endpoint)
    assert repeat.status_code == 200, repeat.text
    assert repeat.json() == initial.json()
    assert events.published == []
    assert (await user_client.delete(f"{thesis}/files/{HANDOUT_PATH}")).status_code == 204
    events.published.clear()
    partial = await user_client.post(endpoint)
    assert partial.status_code == 200, partial.text
    assert [event.data.model_dump()["path"] for event in events.published] == [HANDOUT_PATH]
    assert (await user_client.get(slides)).text == "Свои слайды"
    download = await user_client.get(f"{endpoint}/speech")
    assert download.text == "Свой доклад"
    assert download.headers["etag"] == edit.headers["etag"]


async def test_concurrent_initialization_writes_one_changeset(
    live_app: FastAPI, live_client: AsyncClient
) -> None:
    thesis = await make_thesis(live_app, live_client)
    first, second = await asyncio.gather(
        live_client.post(f"{thesis}/vkr/defense"), live_client.post(f"{thesis}/vkr/defense")
    )
    assert first.status_code == second.status_code == 200, (first.text, second.text)
    assert first.json() == second.json()
    items = (await live_client.get(f"{thesis}/changesets")).json()["items"]
    # Создание ВКР и создание защиты — по одной записи.
    assert len(items) == 2
    assert DEFENSE_PATHS <= await tree_paths(live_client, thesis)


@pytest.mark.parametrize(
    ("body", "loc"),
    [
        ({"chapter_paths": ["chapters/gone.tex"]}, ["body", "chapter_paths", 0]),
        ({"figure_paths": ["chapters/first.tex"]}, ["body", "figure_paths", 0]),
        ({"figure_paths": ["../outside.png"]}, ["body", "figure_paths", 0]),
    ],
)
async def test_invalid_selection_leaves_the_tree_unchanged(
    user_client: AsyncClient, thesis: str, body: dict[str, list[str]], loc: list[str | int]
) -> None:
    previous = await tree_paths(user_client, thesis)
    result = await user_client.post(f"{thesis}/vkr/defense", json=body)
    assert result.status_code == 422, result.text
    assert result.json()["error"]["details"]["errors"][0]["loc"] == loc
    assert await tree_paths(user_client, thesis) == previous


async def test_conflicting_path_leaves_the_tree_unchanged(
    user_client: AsyncClient, thesis: str
) -> None:
    folder = await user_client.post(f"{thesis}/folders", json={"path": HANDOUT_PATH})
    assert folder.status_code == 201, folder.text
    previous = await tree_paths(user_client, thesis)
    result = await user_client.post(f"{thesis}/vkr/defense")
    assert result.status_code == 409, result.text
    assert await tree_paths(user_client, thesis) == previous


async def test_capacity_limit_leaves_the_tree_unchanged(
    user_client: AsyncClient, thesis: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = await user_client.get(f"{thesis}/tree")
    used = sum(item["size"] for item in tree.json()["items"])
    monkeypatch.setattr(service, "PROJECT_MAX_BYTES", used + 1)
    result = await user_client.post(f"{thesis}/vkr/defense")
    assert result.status_code == 413, result.text
    assert (await user_client.get(f"{thesis}/tree")).json() == tree.json()


async def test_foreign_project_is_not_found(
    user_client: AsyncClient, thesis: str, sign_up: SignUp
) -> None:
    await sign_up("foreign@example.com")
    user_client.headers.update(CSRF)
    assert (await user_client.post(f"{thesis}/vkr/defense")).status_code == 404


@pytest.mark.compiler
async def test_initialized_slides_and_handout_compile(
    user_client: AsyncClient,
    thesis: str,
    build_worker: BuildWorker,
    compiler: CompilerClient,
) -> None:
    build_worker.compiler = compiler
    await figure(user_client, thesis)
    created = await user_client.post(f"{thesis}/vkr/defense", json={"figure_paths": [FIGURE]})
    assert created.status_code == 200, created.text

    slides = await _document_pdf(user_client, build_worker, thesis, "slides")
    handout = await _document_pdf(user_client, build_worker, thesis, "handout")
    for pdf in (slides, handout):
        rendered = " ".join(extract_text(io.BytesIO(pdf)).split())
        assert "Тема защиты & иллюстрации" in rendered
        assert "Проверка расчётов" in rendered
        assert "Иллюстрация 1" in rendered
        assert rendered.index("Первая глава") < rendered.index("Вторая глава")
    slide_pages = list(PDFPage.get_pages(io.BytesIO(slides)))
    handout_pages = list(PDFPage.get_pages(io.BytesIO(handout)))
    for page in slide_pages:
        assert page.mediabox == pytest.approx((0, 0, 960, 540), abs=0.1)
    assert 1 < len(handout_pages) < len(slide_pages)
