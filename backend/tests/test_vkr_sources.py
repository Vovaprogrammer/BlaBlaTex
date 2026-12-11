"""Библиотека и производный ресурс biblatex через публичный API."""

import asyncio

from httpx import AsyncClient, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.templates.meta import LIBRARY_BIB_PATH
from app.modules.vkr_sources.models import VkrSource
from tests.file_samples import PDF
from tests.helpers import CreateProject, SignUp
from tests.test_vkr_data import new_vkr

TITLE = r"Справочник по A&B со знаками \ { }"
RECORD = {"kind": "book", "title": TITLE, "authors": ["Иванов, И. И."], "year": 2024}


def manual(**fields: object) -> dict[str, object]:
    return {"source": {"method": "manual", "record": RECORD | fields}}


def check(response: Response, status: int = 200) -> None:
    assert response.status_code == status, response.text


async def test_manual_records_export_bibtex_and_keep_citation_key(user_client: AsyncClient) -> None:
    project = await new_vkr(user_client)
    url = f"{project}/vkr/sources"
    generated = f"{project}/files/{LIBRARY_BIB_PATH}"
    created = await user_client.post(
        url,
        json=manual(
            title=TITLE + "\x07\t", isbn="0-306-40615-2", url="https://example.com/a{b}?q={c}"
        ),
    )
    check(created)
    entry = created.json()
    assert entry["method"] == "manual" and entry["needs_review"]
    assert entry["record"]["title"] == TITLE
    assert entry["record"]["isbn"] == "9780306406157"
    second = await user_client.post(url, json=manual(title="Тот же ISBN", isbn="9780306406157"))
    check(second)
    assert second.json()["id"] == entry["id"]
    assert (await user_client.get(url)).json() == {"items": [entry]}

    bib = await user_client.get(generated)
    check(bib)
    assert "@book{" + entry["cite_key"] + "," in bib.text
    assert r"A\&B со знаками \textbackslash{} \textbraceleft{} \textbraceright{}" in bib.text
    assert "https://example.com/a%7Bb%7D?q=%7Bc%7D" in bib.text
    custom = await user_client.put(
        generated, content=b"override", headers={"Content-Type": "text/plain"}
    )
    check(custom, 403)

    edited = await user_client.patch(
        f"{url}/{entry['id']}", json={"record": RECORD | {"title": "Справочник"}}
    )
    check(edited)
    assert edited.json()["cite_key"] == entry["cite_key"]
    assert "Справочник" in (await user_client.get(generated)).text
    removed = await user_client.delete(f"{url}/{entry['id']}")
    check(removed, 204)
    assert entry["cite_key"] not in (await user_client.get(generated)).text


async def test_preserves_an_existing_file_and_rolls_back_source(user_client: AsyncClient) -> None:
    project = await new_vkr(user_client)
    url = f"{project}/vkr/sources"
    path = f"{project}/files/{LIBRARY_BIB_PATH}"
    written = await user_client.put(
        path, content=b"Old bibliography", headers={"Content-Type": "text/plain"}
    )
    check(written, 201)
    check(await user_client.post(url, json=manual()), 409)
    assert (await user_client.get(url)).json() == {"items": []}
    assert (await user_client.get(path)).text == "Old bibliography"


async def test_pdf_attachment_tracks_replacement_and_removal(user_client: AsyncClient) -> None:
    project = await new_vkr(user_client)
    sources = f"{project}/vkr/sources"
    pdf_path = "materials/source.pdf"

    async def upload() -> Response:
        return await user_client.post(
            f"{project}/upload", files={"files": ("source.pdf", PDF)}, data={"dir": "materials"}
        )

    check(await upload())
    add = await user_client.post(sources, json=manual() | {"pdf_path": pdf_path})
    check(add)
    entry = add.json()
    assert entry["pdf"]["status"] == "pending"
    assert entry["pdf"]["path"] == pdf_path
    source = f"{sources}/{entry['id']}"

    check(await upload())
    current = (await user_client.get(source)).json()
    assert current["pdf"]["file_id"] == entry["pdf"]["file_id"]
    assert current["pdf"]["version"] > entry["pdf"]["version"]
    assert current["pdf"]["status"] == "stale"
    updated = await user_client.patch(source, json={"pdf_path": pdf_path})
    check(updated)
    assert updated.json()["pdf"]["status"] == "pending"

    check(await user_client.delete(f"{project}/files/{pdf_path}"), 204)
    assert (await user_client.get(source)).json()["pdf"] is None


async def test_access_and_project_cleanup(
    user_client: AsyncClient,
    sign_up: SignUp,
    create_project: CreateProject,
    db_session: AsyncSession,
) -> None:
    project = await new_vkr(user_client)
    url = f"{project}/vkr/sources"
    added = await user_client.post(url, json=manual())
    check(added)
    entry = added.json()
    token = await user_client.post("/api/v1/tokens", json={"name": "Проверка чтения"})
    check(token, 201)
    token_headers = {"Authorization": f"Bearer {token.json()['token']}"}
    assert (await user_client.get(url, headers=token_headers)).json() == {"items": [entry]}
    check(await user_client.post(url, json=manual(), headers=token_headers), 403)

    await sign_up("foreign-library@example.com")
    foreign = await new_vkr(user_client)
    check(await user_client.get(url), 404)
    check(await user_client.get(f"{foreign}/vkr/sources/{entry['id']}"), 404)
    check(
        await user_client.post(
            f"{foreign}/vkr/sources", json=manual() | {"pdf_path": "materials/a.pdf"}
        ),
        404,
    )
    lab = await create_project("test-lab")
    check(await user_client.get(f"/api/v1/projects/{lab['id']}/vkr/sources"), 422)

    remove = await user_client.delete(project, headers=token_headers)
    check(remove, 204)
    assert await db_session.scalar(select(func.count()).select_from(VkrSource)) == 0


async def test_concurrent_additions_are_deduplicated(live_client: AsyncClient) -> None:
    project = await new_vkr(live_client)
    url = f"{project}/vkr/sources"
    first, second = await asyncio.gather(
        live_client.post(url, json=manual(doi="https://doi.org/10.1000%2Ftest")),
        live_client.post(url, json=manual(doi="10.1000/TEST")),
    )
    check(first)
    check(second)
    assert first.json() == second.json()
    assert (await live_client.get(url)).json() == {"items": [first.json()]}
