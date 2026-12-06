"""REST для одной карты и страницы выбранной сборки ВКР."""

from uuid import UUID

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.builds.models import Build
from tests.helpers import CreateProject, SignUp
from tests.test_bearer_auth import issue_token

PROJECTS = "/api/v1/projects"


async def test_outline_and_search_use_cookie_and_pat(
    user_client: AsyncClient, create_project: CreateProject
) -> None:
    pid = (await create_project("test-vkr"))["id"]
    url = f"{PROJECTS}/{pid}"
    path = "chapters/intro.tex"
    before = await user_client.get(f"{url}/files/{path}")
    saved = await user_client.put(
        f"{url}/files/{path}",
        content="\\chapter*{Введение}\nЦель работы — проверить карту.\n",
        headers={"If-Match": before.headers["etag"], "Content-Type": "text/plain"},
    )
    assert saved.status_code == 200
    browser = await user_client.get(f"{url}/vkr/outline")
    assert browser.status_code == 200, browser.text
    token = await issue_token(user_client)
    headers = {"Authorization": f"Bearer {token['token']}"}
    response = await user_client.get(f"{url}/vkr/outline", headers=headers)
    assert response.status_code == 200 and response.json() == browser.json()
    outline = response.json()
    section = outline["sections"][0]
    assert section["heading"]["path"] == path
    assert "own_ranges" not in section
    assert outline["introduction"]["goal"] == "проверить карту."

    parameters = {
        "q": "КАРТУ",
        "section_id": section["section_id"],
        "source_revision": outline["source_revision"],
    }
    found = await user_client.get(f"{url}/vkr/search", params=parameters, headers=headers)
    assert found.status_code == 200, found.text
    hit = found.json()["items"][0]
    assert (hit["path"], hit["line"]) == (path, 2)
    assert hit["locations"][0]["section_id"] == section["section_id"]
    assert hit["locations"][0]["chapter_id"] == section["section_id"]
    assert hit["locations"][0]["source"]["version"] == saved.json()["version"]
    invalid = await user_client.get(
        f"{url}/vkr/search", params={"q": "цель", "section_id": section["section_id"]}
    )
    assert invalid.status_code == 422
    missing = await user_client.get(
        f"{url}/vkr/search", params={**parameters, "source_revision": "a" * 64}
    )
    assert missing.status_code == 404


async def test_outline_and_build_access_are_scoped_to_owner_and_project(
    user_client: AsyncClient,
    create_project: CreateProject,
    sign_up: SignUp,
    db_session: AsyncSession,
) -> None:
    pid = UUID((await create_project("test-vkr"))["id"])
    other = UUID((await create_project("test-vkr"))["id"])
    project = f"{PROJECTS}/{pid}/vkr"
    outline = (await user_client.get(f"{project}/outline")).json()
    section = outline["sections"][0]
    own_build = Build(project_id=pid, status="ok", document="electronic", engine="xelatex")
    another_build = Build(project_id=other, status="ok", document="electronic", engine="xelatex")
    db_session.add_all([own_build, another_build])
    await db_session.commit()
    url = f"{project}/outline/{section['section_id']}/page"
    params = {"source_revision": outline["source_revision"], "build_id": str(own_build.id)}
    response = await user_client.get(url, params=params)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "build_id": str(own_build.id),
        "document": "electronic",
        "status": "unavailable",
        "first_page": None,
    }
    token = await issue_token(user_client)
    bearer = {"Authorization": f"Bearer {token['token']}"}
    assert (await user_client.get(url, params=params, headers=bearer)).status_code == 403
    wrong_build = {**params, "build_id": str(another_build.id)}
    assert (await user_client.get(url, params=wrong_build, headers=bearer)).status_code == 404

    await sign_up("foreign-outline@example.com")
    assert (await user_client.get(f"{project}/outline")).status_code == 404
    assert (await user_client.get(f"{project}/search", params={"q": "введение"})).status_code == 404
    assert (await user_client.get(url, params=params)).status_code == 404
