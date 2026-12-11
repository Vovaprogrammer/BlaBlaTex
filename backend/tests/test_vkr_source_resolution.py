"""Добавление источников через каталоги, веб-страницы и готовый текст PDF."""

import asyncio
import socket
from collections.abc import Callable
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.materials import service as materials
from app.modules.projects import service as projects
from app.modules.vkr_sources import catalog, website
from tests.file_samples import PDF
from tests.test_vkr_data import new_vkr
from tests.test_vkr_sources import check, manual

DOI = "10.1000/test-source"
CROSSREF = {
    "DOI": DOI,
    "type": "journal-article",
    "title": ["Статья в Crossref"],
    "author": [{"family": "Иванов", "given": "Иван"}],
    "published": {"date-parts": [[2023]]},
    "container-title": ["Журнал"],
    "volume": "5",
    "issue": "1",
    "page": "33-40",
}
OPENALEX = {
    "id": "https://openalex.org/W123",
    "title": "Книга в OpenAlex",
    "type": "book",
    "publication_year": 2024,
    "ids": {"isbn": ["9780306406157"]},
    "authorships": [{"author": {"display_name": "Автор книги"}}],
    "biblio": {"first_page": "1", "last_page": "160"},
}
type Addresses = list[tuple[int, int, int, str, tuple[str, int]]]


def use_mock(
    monkeypatch: pytest.MonkeyPatch,
    module: object,
    handler: Callable[[httpx.Request], httpx.Response],
) -> None:
    monkeypatch.setattr(
        module, "http_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )


async def test_catalog_search_resolves_and_adds_both_providers(
    app: FastAPI, user_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = await new_vkr(user_client)
    root = f"{project}/vkr/sources"
    app.state.settings.crossref_contact_email = "catalog@example.org"
    app.state.settings.openalex_api_key = SecretStr("mock-catalog-key")
    calls: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        params = request.url.params
        if request.url.host == "api.crossref.org":
            assert params["mailto"] == "catalog@example.org"
            assert "Authorization" not in request.headers
            if request.url.path.endswith(DOI):
                return httpx.Response(200, json={"message": CROSSREF})
            assert (
                params.get("query.bibliographic") == "Источники"
                or params.get("filter") == "isbn:9780306406157"
            )
            return httpx.Response(200, json={"message": {"items": [CROSSREF]}})
        assert request.url.host == "api.openalex.org"
        assert request.headers["Authorization"] == "Bearer mock-catalog-key"
        assert "api_key" not in params
        if request.url.path.endswith("W123"):
            return httpx.Response(200, json=OPENALEX)
        assert params.get("search") == "Источники" or params.get("filter") == "isbn:9780306406157"
        return httpx.Response(200, json={"results": [OPENALEX]})

    use_mock(monkeypatch, catalog, respond)
    result = await user_client.get(f"{root}/catalog", params={"query": "Источники"})
    check(result)
    candidates = result.json()["items"]
    assert {item["method"] for item in candidates} == {"crossref", "openalex"}

    by_isbn = await user_client.get(
        f"{root}/catalog", params={"query": "0-306-40615-2", "by": "isbn"}
    )
    check(by_isbn)
    assert any(item["external_id"] == "W123" for item in by_isbn.json()["items"])

    for item in candidates:
        lookup = {"method": item["method"], "external_id": item["external_id"]}
        preview = await user_client.post(f"{root}/resolve", json=lookup)
        check(preview)
        created = await user_client.post(root, json={"source": lookup})
        check(created)
        assert created.json()["record"] == preview.json()["record"]
        assert created.json()["method"] == item["method"]
        duplicate = await user_client.post(root, json={"source": lookup})
        check(duplicate)
        assert duplicate.json()["id"] == created.json()["id"]
    assert len((await user_client.get(root)).json()["items"]) == 2
    assert len(calls) == 10


async def test_partial_catalog_failure_and_keyless_access(
    user_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = await new_vkr(user_client)
    root = f"{project}/vkr/sources"
    broken = False

    def respond(request: httpx.Request) -> httpx.Response:
        assert "Authorization" not in request.headers
        if request.url.host == "api.crossref.org":
            return httpx.Response(429)
        if broken:
            raise httpx.ReadTimeout("Описание сбоя из внешнего запроса")
        assert request.url.params["search"] == "Книга"
        return httpx.Response(200, json={"results": [OPENALEX]})

    use_mock(monkeypatch, catalog, respond)
    token = await user_client.post("/api/v1/tokens", json={"name": "Чтение каталога"})
    check(token, 201)
    auth = {"Authorization": f"Bearer {token.json()['token']}"}
    result = await user_client.get(f"{root}/catalog", params={"query": "Книга"}, headers=auth)
    check(result)
    assert [item["external_id"] for item in result.json()["items"]] == ["W123"]
    assert result.json()["unavailable"] == ["crossref"]
    check(
        await user_client.post(
            f"{root}/resolve", headers=auth, json={"method": "openalex", "external_id": "W123"}
        ),
        403,
    )

    broken = True
    error = await user_client.get(f"{root}/catalog", params={"query": "Книга"})
    check(error, 503)
    assert "Описание сбоя" not in error.text
    check(await user_client.get(f"{root}/catalog", params={"query": "123", "by": "isbn"}), 422)


async def test_web_source_uses_validated_ip_at_each_redirect(
    user_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = await new_vkr(user_client)
    root = f"{project}/vkr/sources"
    lookup = {"method": "website", "url": "https://example.com/start#skip"}
    dns = {"example.com": "93.184.215.14", "www.example.org": "93.184.215.15"}
    requests: list[httpx.Request] = []

    async def getaddrinfo(host: str, port: int, **_: int) -> Addresses:
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (dns[host], port))]

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.host == dns[request.headers["Host"]]
        assert request.extensions["sni_hostname"] == request.headers["Host"]
        assert "Cookie" not in request.headers and "Authorization" not in request.headers
        if request.url.path == "/start":
            return httpx.Response(
                302,
                headers={"location": "https://www.example.org/page", "set-cookie": "x=1"},
            )
        return httpx.Response(
            200,
            stream=httpx.ByteStream(
                b"<html><head><title>Paper &amp; Science</title></head></html>"
            ),
            headers={"content-type": "text/html; charset=utf-8"},
        )

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", getaddrinfo)
    use_mock(monkeypatch, website, respond)
    result = await user_client.post(f"{root}/resolve", json=lookup)
    check(result)
    assert result.json()["record"]["title"] == "Paper & Science"
    assert result.json()["record"]["url"] == "https://www.example.org/page"
    assert result.json()["record"]["accessed_on"]
    assert result.json()["needs_review"] is False
    assert len(requests) == 2

    created = await user_client.post(root, json={"source": lookup})
    check(created)
    second = await user_client.post(root, json={"source": lookup})
    check(second)
    assert created.json()["id"] == second.json()["id"]

    dns["www.example.org"] = "127.0.0.1"
    before = len(requests)
    check(await user_client.post(f"{root}/resolve", json=lookup), 422)
    assert len(requests) == before + 1
    check(
        await user_client.post(
            f"{root}/resolve", json=lookup | {"url": "https://example.com:8443"}
        ),
        422,
    )
    assert len(requests) == before + 1


async def test_pdf_metadata_and_stale_selection(
    user_client: httpx.AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = await new_vkr(user_client)
    root = f"{project}/vkr/sources"
    path = "materials/Source PDF.pdf"

    async def upload() -> int:
        response = await user_client.post(
            f"{project}/upload", files={"files": ("Source PDF.pdf", PDF)}, data={"dir": "materials"}
        )
        check(response)
        return int(response.json()["items"][0]["version"])

    version = await upload()
    lookup = {"method": "pdf", "path": path, "version": version}
    pending = await user_client.post(f"{root}/resolve", json=lookup)
    check(pending)
    assert pending.json()["record"]["title"] == "Source PDF"
    assert pending.json()["record"]["doi"] is None
    assert pending.json()["needs_review"]

    file = await projects.find_file(db_session, UUID(project.rsplit("/", 1)[-1]), path)
    assert file is not None
    start = await materials.claim(db_session, file.id)
    assert start is not None
    assert await materials.save_result(
        db_session,
        file.id,
        start,
        materials.Outcome(
            status="ready",
            text=f"Частное содержание статьи. DOI: {DOI}. \nРезюме.",
            method="pdfminer",
        ),
    )
    await db_session.commit()

    def respond(request: httpx.Request) -> httpx.Response:
        assert "Резюме" not in request.url.path and not request.content
        if request.url.host == "api.crossref.org":
            assert request.url.path.endswith(DOI)
            return httpx.Response(200, json={"message": CROSSREF})
        return httpx.Response(429)

    use_mock(monkeypatch, catalog, respond)
    preview = await user_client.post(f"{root}/resolve", json=lookup)
    check(preview)
    assert preview.json()["method"] == "pdf"
    assert preview.json()["record"]["doi"] == DOI
    assert preview.json()["record"]["title"] == "Статья в Crossref"

    created = await user_client.post(root, json={"source": lookup})
    check(created)
    assert created.json()["pdf"]["status"] == "ready"

    async def replace_while_resolving(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.crossref.org":
            assert await upload() != version
        return respond(request)

    monkeypatch.setattr(
        catalog,
        "http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(replace_while_resolving)),
    )
    stale = await user_client.post(root, json={"source": lookup})
    check(stale, 412)
    assert stale.json()["error"]["code"] == "file_conflict"
    assert len((await user_client.get(root)).json()["items"]) == 1


async def test_distinct_chapter_dois_with_same_isbn_are_preserved(
    user_client: httpx.AsyncClient,
) -> None:
    project = await new_vkr(user_client)
    sources = f"{project}/vkr/sources"
    first = await user_client.post(
        sources, json=manual(kind="article", doi="10.1000/chapter-a", isbn="9780306406157")
    )
    second = await user_client.post(
        sources, json=manual(kind="article", doi="10.1000/chapter-b", isbn="9780306406157")
    )
    check(first)
    check(second)
    assert first.json()["id"] != second.json()["id"]
