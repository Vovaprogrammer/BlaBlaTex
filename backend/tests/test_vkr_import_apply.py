"""Предпросмотр, атомарное применение и конкурирующие правки ВКР."""

from uuid import uuid4

import pytest
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.modules.projects import service as projects
from app.modules.projects.history import ProjectChange
from app.modules.projects.models import File
from tests.helpers import CreateProject
from tests.test_bearer_auth import issue_token

_INTRO = "chapters/intro.tex"
_BODY = "\\chapter{Введение}\nИсходный абзац.\n\\chapter{Соседняя глава}\nСохранённая строка.\n"


@pytest.fixture
async def project_url(create_project: CreateProject) -> str:
    project = await create_project("test-vkr")
    return f"/api/v1/projects/{project['id']}"


async def write(client: AsyncClient, project_url: str, text: str) -> None:
    url = f"{project_url}/files/{_INTRO}"
    previous = await client.get(url)
    response = await client.put(
        url,
        content=text,
        headers={"If-Match": previous.headers["etag"], "Content-Type": "text/plain"},
    )
    assert response.status_code == 200, response.text


async def paste(client: AsyncClient, project_url: str, text: str) -> str:
    response = await client.post(
        f"{project_url}/vkr/imports/text", json={"request_id": str(uuid4()), "text": text}
    )
    assert response.status_code == 201, response.text
    return f"{project_url}/vkr/imports/{response.json()['import_id']}"


async def target_preview(
    client: AsyncClient,
    project_url: str,
    import_url: str,
    mode: str = "replace_chapter",
) -> str:
    outline = (await client.get(f"{project_url}/vkr/outline")).json()
    response = await client.post(
        f"{import_url}/previews",
        json={
            "mode": mode,
            "section_id": outline["sections"][0]["section_id"],
            "source_revision": outline["source_revision"],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["preview_id"]


async def test_replacement_preserves_independent_edits_and_replay(
    user_client: AsyncClient,
    project_url: str,
) -> None:
    await write(user_client, project_url, _BODY)
    import_url = await paste(user_client, project_url, "Готовый абзац [5].\n\n- Первый\n- Второй")
    preview_id = await target_preview(user_client, project_url, import_url)
    await write(user_client, project_url, _BODY.replace("Сохранённая строка.", "Правка студента."))
    token = await issue_token(user_client)
    bearer = {"Authorization": f"Bearer {token['token']}"}
    apply = await user_client.put(
        f"{import_url}/apply", json={"preview_id": preview_id}, headers=bearer
    )
    assert apply.status_code == 200, apply.text
    same = await user_client.put(
        f"{import_url}/apply", json={"preview_id": preview_id}, headers=bearer
    )
    assert same.json() == apply.json()
    expected = (await user_client.get(f"{project_url}/files/{_INTRO}")).text
    assert "Готовый абзац [5]." in expected
    assert r"\begin{itemize}" in expected and r"\item Первый" in expected
    assert "Правка студента." in expected
    assert "Исходный абзац." not in expected
    changes = await user_client.get(f"{project_url}/changesets")
    assert changes.status_code == 200, changes.text
    assert any(
        item["id"] == apply.json()["changeset_id"] and item["author"] == "mcp"
        for item in changes.json()["items"]
    )
    assert (await user_client.get(import_url)).json()["status"] == "applied"


async def test_replacement_conflicts_after_edit_then_can_repreview(
    user_client: AsyncClient,
    project_url: str,
) -> None:
    await write(user_client, project_url, _BODY)
    import_url = await paste(user_client, project_url, "Готовый текст главы.")
    preview_id = await target_preview(user_client, project_url, import_url)
    edited = _BODY.replace("Исходный абзац.", "Параллельная правка этой главы.")
    await write(user_client, project_url, edited)
    conflict = await user_client.put(f"{import_url}/apply", json={"preview_id": preview_id})
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "file_conflict"
    assert (await user_client.get(f"{project_url}/files/{_INTRO}")).text == edited

    next_id = await target_preview(user_client, project_url, import_url, "append_chapter")
    assert (
        await user_client.put(f"{import_url}/apply", json={"preview_id": preview_id})
    ).status_code == 409
    assert (
        await user_client.put(f"{import_url}/apply", json={"preview_id": next_id})
    ).status_code == 200
    contents = (await user_client.get(f"{project_url}/files/{_INTRO}")).text
    assert contents.index("Параллельная правка этой главы.") < contents.index(
        "Готовый текст главы."
    )
    assert contents.index("Готовый текст главы.") < contents.index(r"\chapter{Соседняя глава}")


async def test_changeset_rolls_back_after_first_file_and_retry_is_safe(
    user_client: AsyncClient,
    project_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import_url = await paste(
        user_client, project_url, "Имя\tЗначение\nПример\t10%\n\n\\input{other}"
    )
    preview = await user_client.post(
        f"{import_url}/previews", json={"mode": "new_chapter", "title": "Новая"}
    )
    assert preview.status_code == 201, preview.text
    payload = preview.json()
    before = (await user_client.get(f"{project_url}/files/thesis.tex")).text
    chapter = payload["files"][1]
    assert r"\begin{tabular}" in chapter["after"]
    assert r"10\%" in chapter["after"]
    assert r"\input{other}" not in chapter["after"]
    original = projects._store_text
    attempted: list[str] = []

    async def interrupted(
        session: AsyncSession,
        change: ProjectChange,
        file: File | None,
        path: str,
        content: str,
        size: int,
    ) -> File:
        attempted.append(path)
        if len(attempted) == 2:
            raise AppError(ErrorCode.INTERNAL, "Сбой сохранения.", 500)
        return await original(session, change, file, path, content, size)

    with monkeypatch.context() as change:
        change.setattr(projects, "_store_text", interrupted)
        failed = await user_client.put(
            f"{import_url}/apply", json={"preview_id": payload["preview_id"]}
        )
    assert failed.status_code == 500, failed.text
    assert attempted == ["thesis.tex", chapter["path"]]
    assert (await user_client.get(f"{project_url}/files/thesis.tex")).text == before
    assert (await user_client.get(f"{project_url}/files/{chapter['path']}")).status_code == 404
    assert (await user_client.get(import_url)).json()["status"] == "ready"

    success = await user_client.put(
        f"{import_url}/apply", json={"preview_id": payload["preview_id"]}
    )
    assert success.status_code == 200, success.text
    assert (await user_client.get(f"{project_url}/files/{chapter['path']}")).status_code == 200
    edited = await projects_text_edit(user_client, project_url)
    assert edited.json()["version"]
    diff = await user_client.get(f"/api/v1/changesets/{success.json()['changeset_id']}/diff")
    assert diff.status_code == 200
    assert len(diff.json()["files"]) >= 2


async def projects_text_edit(client: AsyncClient, project_url: str) -> Response:
    url = f"{project_url}/files/thesis.tex"
    current = await client.get(url)
    return await client.put(
        url,
        content=current.text + "% отдельная правка\n",
        headers={"If-Match": current.headers["etag"], "Content-Type": "text/plain"},
    )


async def test_replacement_edits_each_part_once_and_preserves_other_chapters(
    user_client: AsyncClient,
    project_url: str,
) -> None:
    detail = "chapters/details.tex"
    kept = "chapters/kept.tex"
    for path, content in (
        (detail, "\\section{Прежний подраздел}\nПрежняя детализация.\n"),
        (kept, "Материал соседней главы.\n"),
    ):
        created = await user_client.put(
            f"{project_url}/files/{path}", content=content, headers={"Content-Type": "text/plain"}
        )
        assert created.status_code == 201, created.text
    original = (
        "\\chapter{Введение}\n"
        "Абзац перед подразделом.\n"
        "\\input{chapters/details}\n"
        "Абзац после подраздела.\n"
        "\\chapter{Соседняя глава}\n"
        "\\input{chapters/kept}\n"
        "Текст соседней главы.\n"
    )
    await write(user_client, project_url, original)
    import_url = await paste(user_client, project_url, "Новый основной текст.")
    preview_id = await target_preview(user_client, project_url, import_url)
    await write(
        user_client, project_url, original.replace("Текст соседней главы.", "Независимая правка.")
    )
    applied = await user_client.put(f"{import_url}/apply", json={"preview_id": preview_id})
    assert applied.status_code == 200, applied.text
    heading_file = (await user_client.get(f"{project_url}/files/{_INTRO}")).text
    assert heading_file.count(r"\chapter{Введение}") == 1
    assert heading_file.count(r"\input{chapters/details}") == 1
    assert "Новый основной текст." in heading_file
    assert "Абзац" not in heading_file
    assert r"\chapter{Соседняя глава}" in heading_file and "Независимая правка." in heading_file
    assert (await user_client.get(f"{project_url}/files/{detail}")).text == ""
    assert (
        await user_client.get(f"{project_url}/files/{kept}")
    ).text == "Материал соседней главы.\n"


async def test_replacement_rejects_part_included_by_two_chapters(
    user_client: AsyncClient,
    project_url: str,
) -> None:
    detail = "chapters/shared.tex"
    created = await user_client.put(
        f"{project_url}/files/{detail}",
        content="Общий текст.\n",
        headers={"Content-Type": "text/plain"},
    )
    assert created.status_code == 201, created.text
    include = "\\input{chapters/shared}\n"
    original = f"\\chapter{{Введение}}\n{include}\\chapter{{Соседняя глава}}\n{include}"
    await write(user_client, project_url, original)
    import_url = await paste(user_client, project_url, "Замена.")
    outline = (await user_client.get(f"{project_url}/vkr/outline")).json()
    response = await user_client.post(
        f"{import_url}/previews",
        json={
            "mode": "replace_chapter",
            "section_id": outline["sections"][0]["section_id"],
            "source_revision": outline["source_revision"],
        },
    )
    assert response.status_code == 409, response.text
    assert "нескольких местах" in response.json()["error"]["message"]
    assert (await user_client.get(f"{project_url}/files/{detail}")).text == "Общий текст.\n"
