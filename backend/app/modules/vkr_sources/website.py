"""Чтение заголовка указанной публичной веб-страницы."""

import asyncio
import socket
from datetime import date
from html.parser import HTMLParser
from ipaddress import IPv4Address, IPv6Address, IPv6Network, ip_address

import httpx

from app.core.errors import AppError, ErrorCode, request_error
from app.modules.vkr_sources.identifiers import clean_text, normalize_url
from app.modules.vkr_sources.schemas import VkrSourceCandidate, VkrSourceRecord

_REDIRECTS = frozenset({301, 302, 303, 307, 308})
_HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})
_MAX_HTML_BYTES = 256 * 1024
_MAX_REDIRECTS = 3
_EMBEDDED_IP = tuple(
    IPv6Network(value) for value in ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16")
)


class _PageTitle(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.inside_title = False
        self.title: list[str] = []
        self.open_graph_title: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title":
            self.inside_title = True
        elif tag == "meta":
            properties = dict(attrs)
            if properties.get("property") == "og:title" and self.open_graph_title is None:
                self.open_graph_title = properties.get("content")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.inside_title = False

    def handle_data(self, data: str) -> None:
        if self.inside_title:
            self.title.append(data)


def http_client() -> httpx.AsyncClient:
    # Клиент живёт один переход: ни сокеты, ни cookie сайта не переезжают на другой адрес.
    return httpx.AsyncClient(
        timeout=4.0,
        trust_env=False,
        follow_redirects=False,
        headers={
            "User-Agent": "BlaBlaTex/1.0",
            "Accept": "text/html, application/xhtml+xml",
            "Accept-Encoding": "identity",
        },
    )


def _invalid_address() -> AppError:
    return request_error(["body", "url"], "Укажите адрес публичной веб-страницы HTTP или HTTPS")


def _remote_website() -> AppError:
    return AppError(ErrorCode.INTERNAL, "Веб-страница временно недоступна", 503)


def _website_url(value: str) -> httpx.URL:
    url = normalize_url(value)
    if url is None or len(str(url)) > 2048:
        raise _invalid_address()
    if url.port is not None and url.port != (443 if url.scheme == "https" else 80):
        raise _invalid_address()
    return url


def _is_public(address: IPv4Address | IPv6Address) -> bool:
    if isinstance(address, IPv6Address):
        if address.ipv4_mapped is not None:
            return _is_public(address.ipv4_mapped)
        if address.scope_id is not None or any(address in network for network in _EMBEDDED_IP):
            return False
    return address.is_global and not address.is_multicast and not address.is_reserved


async def _public_ip(url: httpx.URL) -> str:
    host = url.raw_host.decode("ascii")
    port = 443 if url.scheme == "https" else 80
    entries = await asyncio.get_running_loop().getaddrinfo(
        host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
    )
    addresses = {ip_address(entry[4][0]) for entry in entries}
    if not addresses or not all(_is_public(address) for address in addresses):
        raise _invalid_address()
    # Для запроса используем именно проверенный адрес. По имени DNS больше не вызывается.
    return str(min(addresses, key=lambda address: (address.version, int(address))))


async def _read_title(response: httpx.Response) -> str | None:
    mime = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if mime and mime not in _HTML_TYPES:
        raise request_error(["body", "url"], "По этому адресу нет веб-страницы")
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise _remote_website()
    data = bytearray()
    async for chunk in response.aiter_raw(chunk_size=16 * 1024):
        data += chunk[: _MAX_HTML_BYTES - len(data)]
        if len(data) >= _MAX_HTML_BYTES:
            break
    parser = _PageTitle()
    parser.feed(data.decode(response.encoding or "utf-8", errors="replace"))
    title = clean_text("".join(parser.title)) or clean_text(parser.open_graph_title or "")
    return title[:500].rstrip() or None


async def resolve_website(value: str) -> VkrSourceCandidate:
    url = _website_url(value)
    try:
        async with asyncio.timeout(10):
            for _ in range(_MAX_REDIRECTS + 1):
                address = await _public_ip(url)
                async with (
                    http_client() as client,
                    client.stream(
                        "GET",
                        url.copy_with(host=address),
                        headers={"Host": url.netloc.decode("ascii")},
                        extensions={"sni_hostname": url.raw_host.decode("ascii")},
                    ) as response,
                ):
                    if response.status_code in _REDIRECTS:
                        if not (location := response.headers.get("location")):
                            raise _remote_website()
                        url = _website_url(str(url.join(location)))
                        continue
                    if response.status_code == 404:
                        raise AppError(ErrorCode.NOT_FOUND, "Веб-страница не найдена", 404)
                    if response.status_code != 200:
                        raise _remote_website()
                    title = await _read_title(response)
                    return VkrSourceCandidate(
                        method="website",
                        needs_review=title is None,
                        record=VkrSourceRecord(
                            kind="website",
                            title=title or url.host,
                            url=str(url),
                            accessed_on=date.today(),
                        ),
                    )
    except (TimeoutError, OSError, httpx.HTTPError, httpx.InvalidURL, ValueError):
        raise _remote_website() from None
    raise _remote_website()
