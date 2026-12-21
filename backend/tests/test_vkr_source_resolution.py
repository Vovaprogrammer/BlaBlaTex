"""Добавление источников через каталоги, веб-страницы и готовый текст PDF."""

import asyncio
import socket
from collections.abc import Callable
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.materials import service as materials
from app.modules.projects import service as projects
from app.modules.vkr_sources import catalog, website
from app.modules.vkr_sources.identifiers import normalize_doi
from tests.fake_rate_limiter import FakeRateLimiter
from tests.file_samples import PDF
from tests.test_vkr_data import new_vkr
from tests.test_vkr_sources import check, manual

DOI = "10.1000/test-source,example"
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


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://doi.org/10.1000%2Ftext%2Ctest?source=copy#note", "10.1000/text,test"),
        ("https://DX.DOI.ORG/10.1000/encoded%252f", "10.1000/encoded%2f"),
        ("doi: 10.1000/raw%2f", "10.1000/raw%2f"),
        ("https://doi.org/10.1000/test%ZZ", None),
        ("https://doi.org/10.1000/test%FF", None),
        ("https://doi.org/10.1000/test%00", None),
        ("https://example.com/10.1000/test", None),
    ],
)
def test_doi_resolver_path_is_decoded_once(value: str, expected: str | None) -> None:
    assert normalize_doi(value) == expected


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
                assert b"%2C" in request.url.raw_path
                return httpx.Response(200, json={"message": CROSSREF})
            assert (
                params.get("query.bibliographic") == "Источники"
                or params.get("filter") == "isbn:9780306406157"
            )
            return httpx.Response(200, json={"message": {"items": [CROSSREF]}})
        assert request.url.host == "api.openalex.org"
        assert request.headers["Authorization"] == "Bearer mock-catalog-key"
        assert "api_key" not in params
        if request.url.path.endswith(DOI):
            assert b"%2C" in request.url.raw_path
            assert "filter" not in params
            return httpx.Response(200, json=OPENALEX | {"doi": f"https://doi.org/{DOI}"})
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

    by_doi = await user_client.get(
        f"{root}/catalog",
        params={"query": "https://doi.org/10.1000%2Ftest-source%2Cexample", "by": "doi"},
    )
    check(by_doi)
    assert [item["record"]["doi"] for item in by_doi.json()["items"]] == [DOI]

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
    assert len(calls) == 12


async def test_partial_catalog_failure_and_keyless_access(
    user_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, rate_limits: FakeRateLimiter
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
    source_checks = [item for item in rate_limits.checks if item.name == "vkr_source_lookup"]
    assert len(source_checks) == 2 and source_checks[0] == source_checks[1]
    assert source_checks[0].limit.count == 30
    assert source_checks[0].limit.period_s == 300
    check(await user_client.get(f"{root}/catalog", params={"query": "123", "by": "isbn"}), 422)

    def should_not_call(_: httpx.Request) -> httpx.Response:
        pytest.fail("Запрос занял лимит и не должен обращаться к внешнему серверу")

    use_mock(monkeypatch, catalog, should_not_call)
    rate_limits.retry_after = 17
    response = await user_client.get(f"{root}/catalog", params={"query": "Книга"})
    check(response, 429)
    assert response.headers["Retry-After"] == "17"
    chosen = {"method": "crossref", "external_id": DOI}
    check(await user_client.post(f"{root}/resolve", json=chosen), 429)
    check(await user_client.post(root, json={"source": chosen}), 429)
    check(await user_client.post(root, json=manual()))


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
                '<meta charset="windows-1251"><title>Бумага &amp; наука</title>'.encode("cp1251")
            ),
            headers={"content-type": "text/html"},
        )

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", getaddrinfo)
    use_mock(monkeypatch, website, respond)
    result = await user_client.post(f"{root}/resolve", json=lookup)
    check(result)
    assert result.json()["record"]["title"] == "Бумага & наука"
    assert result.json()["record"]["url"] == "https://www.example.org/page"
    assert result.json()["record"]["accessed_on"]
    assert result.json()["needs_review"] is False
    assert len(requests) == 2

    created = await user_client.post(root, json={"source": lookup})
    check(created)
    second = await user_client.post(root, json={"source": lookup})
    check(second)
    assert created.json()["id"] == second.json()["id"]

    different = lookup | {"url": "https://example.com/another"}
    third = await user_client.post(root, json={"source": different})
    check(third)
    assert third.json()["record"]["title"] == created.json()["record"]["title"]
    assert third.json()["id"] != created.json()["id"]

    for address in ("127.0.0.1", "fec0::1"):
        dns["www.example.org"] = address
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
    statements: list[str] = []

    def record_select(_: object, __: object, statement: str, *args: object) -> None:
        if "material_text" in statement.lower():
            statements.append(statement.lower())

    connection = (await db_session.connection()).sync_connection
    event.listen(connection, "before_cursor_execute", record_select)
    try:
        read = await user_client.get(f"{root}/{created.json()['id']}")
    finally:
        event.remove(connection, "before_cursor_execute", record_select)
    check(read)
    assert read.json()["pdf"]["status"] == "ready"
    assert len(statements) == 1
    assert all(field in statements[0] for field in ("material_text.status", "files.version"))
    assert "material_text.text" not in statements[0]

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


@pytest.mark.parametrize("field", ["volume", "issue", "pages"])
async def test_distinct_article_publication_details_are_preserved(
    user_client: httpx.AsyncClient, field: str
) -> None:
    project = await new_vkr(user_client)
    sources = f"{project}/vkr/sources"
    first = await user_client.post(sources, json=manual(kind="article", **{field: "1"}))
    second = await user_client.post(sources, json=manual(kind="article", **{field: "2"}))
    check(first)
    check(second)
    assert first.json()["id"] != second.json()["id"]
