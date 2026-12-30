"""Данные ВКР через тот же поток, что создаёт проекты из шаблонов."""

import asyncio

import pytest
from httpx import AsyncClient

from tests.helpers import TEST_TEMPLATES, CreateProject, SignUp

PROJECTS = "/api/v1/projects"
TITLE = {"topic": r"Сервис для ВКР \ LaTeX", "reviewer": "Иванова И. И."}
ROWS = [
    {"question": "Обзор & цели", "volume_percent": 12.5, "due_date": "2026-12-19"},
    {"question": "Проверка 100%", "volume_percent": None, "due_date": None},
]


async def new_vkr(client: AsyncClient) -> str:
    response = await client.post(
        PROJECTS,
        json={
            "title": "Моя работа",
            "template_slug": "test-vkr",
            "fields": TEST_TEMPLATES["test-vkr"],
            "vkr": {"title": TITLE, "assignment": {"rows": ROWS}},
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["kind"] == "vkr"
    return f"{PROJECTS}/{response.json()['id']}"


async def test_vkr_create_patch_and_profile_use_same_meta(user_client: AsyncClient) -> None:
    project = await new_vkr(user_client)
    url = f"{project}/vkr"
    data = (await user_client.get(url)).json()
    assert data["assignment"]["rows"] == ROWS
    assert data["title"]["supervisor"] is None
    assert data["title"]["topic"] == TITLE["topic"]

    patch = await user_client.patch(
        url,
        json={
            "expected_consultants": [],
            "title": {"reviewer": None, "consultants": [{"full_name": "Орлов", "section": "БЖД"}]},
        },
    )
    assert patch.status_code == 200, patch.text
    assert patch.json()["title"]["reviewer"] is None
    assert patch.json()["title"]["topic"] == TITLE["topic"]
    assert patch.json()["assignment"]["rows"] == ROWS

    profile = (await user_client.get("/api/v1/profile")).json()
    profile |= {"last_name": "Студентов", "group_name": "БВТ2401", "department": "ИиИТ"}
    assert (await user_client.put("/api/v1/profile", json=profile)).status_code == 200
    fields = TEST_TEMPLATES["test-vkr"] | {"topic": "Данные шаблона"}
    assert (await user_client.patch(project, json={"fields": fields})).status_code == 200

    meta = await user_client.get(f"{project}/files/meta.tex")
    assert r"\def\bbtGroup{БВТ2401}" in meta.text
    assert r"\def\bbtVkrDepartment{ИиИТ}" in meta.text
    assert r"\def\bbtTopic{Данные шаблона}" in meta.text
    assert r"\def\bbtVkrTopic{Сервис для ВКР \textbackslash{} LaTeX}" in meta.text
    assert r"#1{Обзор \& цели}{12.5}{19.12.2026}%" in meta.text
    assert r"#1{Проверка 100\%}{}{}%" in meta.text
    assert r"#1{Орлов}{БЖД}%" in meta.text
    assert meta.text.index("Обзор") < meta.text.index("Проверка")


async def test_invalid_assignment_preserves_saved_data_and_meta(user_client: AsyncClient) -> None:
    project = await new_vkr(user_client)
    url = f"{project}/vkr"
    before = await user_client.get(f"{project}/files/meta.tex")

    invalid = await user_client.patch(
        url, json={"assignment": {"rows": [{"question": "Другая строка", "volume_percent": 101}]}}
    )

    assert invalid.status_code == 422
    assert invalid.json()["error"]["details"]["errors"][0]["loc"] == [
        "body",
        "assignment",
        "rows",
        0,
        "volume_percent",
    ]
    assert (await user_client.get(url)).json()["assignment"]["rows"] == ROWS
    after = await user_client.get(f"{project}/files/meta.tex")
    assert after.text == before.text
    assert after.headers["etag"] == before.headers["etag"]

    cleared = await user_client.patch(url, json={"assignment": None, "expected_rows": ROWS})
    assert cleared.status_code == 200
    assert cleared.json()["assignment"]["rows"] == []
    assert cleared.json()["title"]["topic"] == TITLE["topic"]


@pytest.mark.parametrize(
    ("section", "key", "field"),
    [("assignment", "rows", "question"), ("title", "consultants", "full_name")],
)
async def test_parallel_list_edits_detect_conflict(
    live_client: AsyncClient, section: str, key: str, field: str
) -> None:
    project = await new_vkr(live_client)
    url = f"{project}/vkr"
    expected = f"expected_{key}"
    if key == "consultants":
        initial = [{field: "Первый"}, {field: "Второй"}]
        seed = await live_client.patch(url, json={section: {key: initial}, expected: []})
        assert seed.status_code == 200
    original = (await live_client.get(url)).json()[section][key]
    edits = [
        [original[0] | {field: "А"}, original[1]],
        [original[0], original[1] | {field: "Б"}],
    ]
    responses = await asyncio.gather(
        *(live_client.patch(url, json={section: {key: edit}, expected: original}) for edit in edits)
    )
    statuses = [response.status_code for response in responses]
    assert sorted(statuses) == [200, 409]
    assert responses[statuses.index(409)].json()["error"]["code"] == "vkr_conflict"
    saved = (await live_client.get(url)).json()
    assert saved[section][key] == edits[statuses.index(200)]
    meta = f"{project}/files/meta.tex"
    before = await live_client.get(meta)
    for replacement in (None, {key: []}):
        assert (await live_client.patch(url, json={section: replacement})).status_code == 422
        stale = await live_client.patch(url, json={section: replacement, expected: original})
        assert stale.status_code == 409
    assert (await live_client.get(url)).json() == saved
    assert (await live_client.get(meta)).headers["etag"] == before.headers["etag"]


async def test_legacy_template_keeps_its_fields_and_gets_an_empty_draft(
    user_client: AsyncClient, create_project: CreateProject
) -> None:
    project = await create_project("test-vkr")
    url = f"{PROJECTS}/{project['id']}"
    data = await user_client.get(f"{url}/vkr")

    assert data.status_code == 200
    assert data.json()["title"]["topic"] is None
    assert data.json()["assignment"]["rows"] == []
    meta = await user_client.get(f"{url}/files/meta.tex")
    assert r"\def\bbtTopic{Веб-сервис для отчётов}" in meta.text
    assert r"\def\bbtVkrTopic{}" in meta.text


async def test_vkr_api_requires_own_vkr_project(
    user_client: AsyncClient, create_project: CreateProject, sign_up: SignUp
) -> None:
    lab = await create_project("test-lab")
    lab_url = f"{PROJECTS}/{lab['id']}/vkr"
    assert (await user_client.get(lab_url)).status_code == 404
    assert (await user_client.patch(lab_url, json={})).status_code == 404
    invalid = await user_client.post(
        PROJECTS,
        json={
            "title": "ЛР",
            "template_slug": "test-lab",
            "fields": TEST_TEMPLATES["test-lab"],
            "vkr": {},
        },
    )
    assert invalid.status_code == 422
    assert invalid.json()["error"]["details"]["errors"][0]["loc"] == ["body", "vkr"]

    project = await new_vkr(user_client)
    await sign_up("foreign-vkr@example.com")
    assert (await user_client.get(f"{project}/vkr")).status_code == 404
    assert (await user_client.patch(f"{project}/vkr", json={})).status_code == 404


async def test_parallel_vkr_edits_keep_both_fields(live_client: AsyncClient) -> None:
    project = await new_vkr(live_client)
    url = f"{project}/vkr"
    responses = await asyncio.gather(
        live_client.patch(url, json={"title": {"reviewer": "Рецензент"}}),
        live_client.patch(url, json={"title": {"department": "Кафедра"}}),
        live_client.patch(
            project, json={"fields": TEST_TEMPLATES["test-vkr"] | {"topic": "Правка"}}
        ),
    )

    assert [response.status_code for response in responses] == [200, 200, 200]
    meta = await live_client.get(f"{project}/files/meta.tex")
    assert r"\def\bbtVkrReviewer{Рецензент}" in meta.text
    assert r"\def\bbtVkrDepartment{Кафедра}" in meta.text
    assert r"\def\bbtTopic{Правка}" in meta.text
