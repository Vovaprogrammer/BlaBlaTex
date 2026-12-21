"""Поиск и получение библиографических полей Crossref и OpenAlex."""

import asyncio
import json
import re
from collections.abc import Callable, Iterable
from html import unescape
from itertools import zip_longest
from urllib.parse import quote

import httpx
from pydantic import JsonValue

from app.core.config import Settings
from app.core.errors import AppError, ErrorCode, request_error
from app.modules.vkr_sources.identifiers import (
    clean_text,
    normalize_doi,
    normalize_isbn,
    normalize_url,
)
from app.modules.vkr_sources.schemas import (
    Catalog,
    CatalogQueryKind,
    SourceKind,
    VkrCatalogResult,
    VkrCatalogSource,
    VkrSourceCandidate,
    VkrSourceRecord,
)

JsonObject = dict[str, JsonValue]
_CROSSREF = "https://api.crossref.org/works"
_OPENALEX = "https://api.openalex.org/works"
_OPENALEX_FIELDS = "id,doi,ids,title,authorships,publication_year,primary_location,biblio,type"
_RESPONSE_LIMIT = 1024 * 1024
_OPENALEX_ID = re.compile(r"W[0-9]{1,20}")


class CatalogUnavailable(Exception):
    """Каталог не вернул пригодный ответ."""


def unavailable() -> AppError:
    return AppError(ErrorCode.INTERNAL, "Каталог источников временно недоступен", 503)


def http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=5.0,
        trust_env=False,
        follow_redirects=False,
        headers={"User-Agent": "BlaBlaTex/1.0", "Accept": "application/json"},
    )


def _object(value: JsonValue) -> JsonObject:
    return value if isinstance(value, dict) else {}


def _array(value: JsonValue) -> list[JsonValue]:
    return value if isinstance(value, list) else []


def _text(value: JsonValue, length: int = 250) -> str | None:
    if not isinstance(value, str):
        return None
    plain = clean_text(unescape(re.sub(r"</?[A-Za-z][^>]*>", "", value)))
    return plain[:length].rstrip() or None


def _first(value: JsonValue, length: int = 250) -> str | None:
    return next((text for item in _array(value) if (text := _text(item, length))), None)


def _year(value: JsonValue) -> int | None:
    return value if type(value) is int and 1 <= value <= 9999 else None


def _doi(value: JsonValue) -> str | None:
    if not isinstance(value, str) or len(value) > 250:
        return None
    return normalize_doi(value)


def _isbns(value: JsonValue) -> str | None:
    return next(
        (
            isbn
            for item in _array(value)
            if isinstance(item, str) and (isbn := normalize_isbn(item))
        ),
        None,
    )


def _url(value: JsonValue) -> str | None:
    url = normalize_url(value) if isinstance(value, str) else None
    return str(url) if url is not None and len(str(url)) <= 2048 else None


def _kind(value: JsonValue) -> SourceKind:
    if isinstance(value, str):
        if value in ("book", "monograph", "edited-book", "reference-book"):
            return "book"
        if value in ("dissertation", "thesis"):
            return "thesis"
        if value == "standard":
            return "standard"
    return "article"


def _crossref_authors(work: JsonObject) -> list[str]:
    authors = []
    for item in _array(work.get("author"))[:30]:
        person = _object(item)
        name = _text(person.get("name")) or ", ".join(
            part for key in ("family", "given") if (part := _text(person.get(key)))
        )
        if name:
            authors.append(name[:250].rstrip())
    return authors


def _crossref_year(work: JsonObject) -> int | None:
    for key in ("published", "published-print", "published-online", "issued"):
        date_parts = _array(_object(work.get(key)).get("date-parts"))
        dates = _array(date_parts[0]) if date_parts else []
        if dates and (year := _year(dates[0])) is not None:
            return year
    return None


def _crossref(work: JsonObject) -> VkrSourceCandidate | None:
    doi = _doi(work.get("DOI"))
    if doi is None:
        return None
    title = _first(work.get("title"), 500)
    record = VkrSourceRecord(
        kind=_kind(work.get("type")),
        title=title or doi,
        authors=_crossref_authors(work),
        year=_crossref_year(work),
        publication=_first(work.get("container-title")),
        publisher=_text(work.get("publisher")),
        volume=_text(work.get("volume")),
        issue=_text(work.get("issue")),
        pages=_text(work.get("page")),
        doi=doi,
        isbn=_isbns(work.get("ISBN")),
        url=_url(work.get("URL")),
    )
    return _candidate("crossref", doi, record, title)


def _openalex(work: JsonObject) -> VkrSourceCandidate | None:
    value = work.get("id")
    key = value.removeprefix("https://openalex.org/") if isinstance(value, str) else ""
    if not _OPENALEX_ID.fullmatch(key):
        return None
    title = _text(work.get("title"), 500)
    doi = _doi(work.get("doi"))
    affiliations = _array(work.get("authorships"))[:30]
    location = _object(work.get("primary_location"))
    source = _object(location.get("source"))
    biblio = _object(work.get("biblio"))
    first_page = _text(biblio.get("first_page"), 120)
    last_page = _text(biblio.get("last_page"), 120)
    pages = (
        "-".join((first_page, last_page)) if first_page and last_page else first_page or last_page
    )
    record = VkrSourceRecord(
        kind=_kind(work.get("type")),
        title=title or doi or key,
        authors=[
            name
            for item in affiliations
            if (name := _text(_object(_object(item).get("author")).get("display_name")))
        ],
        year=_year(work.get("publication_year")),
        publication=_text(source.get("display_name")),
        publisher=_text(source.get("host_organization_name")),
        volume=_text(biblio.get("volume")),
        issue=_text(biblio.get("issue")),
        pages=pages,
        doi=doi,
        isbn=_isbns(_object(work.get("ids")).get("isbn")),
        url=_url(location.get("landing_page_url")),
    )
    return _candidate("openalex", key, record, title)


def _candidate(
    provider: Catalog, key: str, record: VkrSourceRecord, title: str | None
) -> VkrSourceCandidate:
    return VkrSourceCandidate(
        method=provider,
        external_id=key,
        record=record,
        needs_review=(
            title is None
            or not record.authors
            or record.year is None
            or (record.kind == "article" and record.publication is None)
        ),
    )


def _unique(items: Iterable[VkrSourceCandidate], limit: int) -> list[VkrSourceCandidate]:
    keys: set[tuple[str, str]] = set()
    result = []
    for item in items:
        record = item.record
        if record.doi is not None:
            key = ("doi", record.doi)
        elif record.isbn is not None and record.kind == "book":
            key = ("isbn", record.isbn)
        else:
            key = (item.method, item.external_id or "")
        if key not in keys:
            keys.add(key)
            result.append(item)
        if len(result) == limit:
            break
    return result


class CatalogClient:
    def __init__(self, http: httpx.AsyncClient, settings: Settings) -> None:
        self.http = http
        self.settings = settings

    async def _get(self, provider: Catalog, url: str, params: dict[str, str]) -> JsonObject | None:
        headers = {}
        if provider == "crossref" and self.settings.crossref_contact_email is not None:
            params = {**params, "mailto": self.settings.crossref_contact_email}
        if provider == "openalex" and self.settings.openalex_api_key is not None:
            headers["Authorization"] = f"Bearer {self.settings.openalex_api_key.get_secret_value()}"
        try:
            async with (
                asyncio.timeout(7),
                self.http.stream("GET", url, params=params, headers=headers) as response,
            ):
                if response.status_code == 404:
                    return None
                if response.status_code != 200:
                    raise CatalogUnavailable()
                body = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=32 * 1024):
                    body.extend(chunk)
                    if len(body) > _RESPONSE_LIMIT:
                        raise CatalogUnavailable()
                outcome: JsonValue = json.loads(body)
                if isinstance(outcome, dict):
                    return outcome
        except (TimeoutError, httpx.HTTPError, ValueError):
            raise CatalogUnavailable() from None
        raise CatalogUnavailable()

    async def _find(
        self, provider: Catalog, query: str, by: CatalogQueryKind, limit: int
    ) -> list[VkrSourceCandidate]:
        parse: Callable[[JsonObject], VkrSourceCandidate | None]
        if provider == "crossref":
            parse = _crossref
            if by == "doi":
                raw = await self._get(provider, f"{_CROSSREF}/{quote(query, safe='')}", {})
                works = [_object(_object(raw).get("message"))] if raw is not None else []
            else:
                params = {"rows": str(limit)}
                if by == "isbn":
                    params["filter"] = f"isbn:{query}"
                else:
                    params["query.bibliographic"] = query
                raw = await self._get(provider, _CROSSREF, params)
                works = [
                    _object(item)
                    for item in _array(_object(_object(raw).get("message")).get("items"))
                ]
        else:
            parse = _openalex
            params = {"select": _OPENALEX_FIELDS}
            if by == "doi":
                url = f"{_OPENALEX}/https://doi.org/{quote(query, safe='')}"
                raw = await self._get(provider, url, params)
                works = [raw] if raw is not None else []
            else:
                params["per_page"] = str(limit)
                if by == "isbn":
                    params["filter"] = f"isbn:{query}"
                else:
                    params["search"] = query
                raw = await self._get(provider, _OPENALEX, params)
                works = [_object(item) for item in _array(_object(raw).get("results"))]
        return [
            item
            for work in works[:limit]
            if (item := parse(work)) is not None and (by != "doi" or item.record.doi == query)
        ]

    async def search(self, query: str, by: CatalogQueryKind, limit: int) -> VkrCatalogResult:
        clean = clean_text(query)
        if by == "doi":
            clean = normalize_doi(clean) or ""
        elif by == "isbn":
            clean = normalize_isbn(clean) or ""
        if not clean:
            raise request_error(["query", "query"], "Укажите действительный DOI, ISBN или название")

        async def find(provider: Catalog) -> tuple[Catalog, list[VkrSourceCandidate] | None]:
            try:
                return provider, await self._find(provider, clean, by, limit)
            except CatalogUnavailable:
                return provider, None

        crossref, openalex = await asyncio.gather(find("crossref"), find("openalex"))
        failed = [provider for provider, items in (crossref, openalex) if items is None]
        if len(failed) == 2:
            raise unavailable()
        results = (
            item
            for pair in zip_longest(crossref[1] or [], openalex[1] or [])
            for item in pair
            if item is not None
        )
        return VkrCatalogResult(
            items=_unique(results, limit),
            unavailable=failed,
        )

    async def resolve(self, lookup: VkrCatalogSource) -> VkrSourceCandidate:
        key = lookup.external_id
        try:
            if lookup.method == "crossref":
                doi = normalize_doi(key)
                if doi is None:
                    raise request_error(["body", "external_id"], "Укажите DOI записи Crossref")
                results = await self._find("crossref", doi, "doi", 1)
                item = results[0] if results else None
            else:
                if not _OPENALEX_ID.fullmatch(key):
                    raise request_error(["body", "external_id"], "Укажите идентификатор OpenAlex")
                raw = await self._get(
                    "openalex", f"{_OPENALEX}/{key}", {"select": _OPENALEX_FIELDS}
                )
                item = _openalex(raw) if raw is not None else None
        except CatalogUnavailable:
            raise unavailable() from None
        if item is None:
            raise AppError(ErrorCode.NOT_FOUND, "Запись не найдена в каталоге", 404)
        return item
