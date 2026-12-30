"""Асинхронный клиент REST API BlaBlaTex."""

import asyncio
import logging
import os
from types import TracebackType
from typing import Self
from urllib.parse import unquote, urlsplit

import httpx

# HTTP-клиенты на INFO пишут URL, включая имена файлов и параметры запросов.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)

VPN_HELP = "https://github.com/Vovaprogrammer/BlaBlaTex/blob/main/docs/mcp.md#vpn"


class APIError(Exception):
    """Понятная пользователю ошибка API, пригодная для передачи модели."""

    def __init__(self, message: str, *, code: str | None = None, status: int | None = None) -> None:
        super().__init__(message[:4960] + "… [ответ сокращён]" if len(message) > 5000 else message)
        self.code = code
        self.status = status


class BlaBlaTexClient:
    """REST-клиент; владение соединением ограничено async with."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        token: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        base_url = (
            base_url
            if base_url is not None
            else os.environ.get("BLABLATEX_URL", "http://localhost:8765")
        )
        token = token if token is not None else os.environ.get("BLABLATEX_TOKEN", "")
        try:
            url = httpx.URL(base_url)
            valid = (
                url.scheme in ("http", "https")
                and bool(url.host)
                and not url.userinfo
                and not url.query
                and not url.fragment
            )
        except (httpx.InvalidURL, ValueError):
            valid = False
        if not valid:
            raise APIError("Проверьте BLABLATEX_URL: нужен адрес HTTP(S) без учётных данных")
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        self._http = httpx.AsyncClient(
            base_url=f"{base_url.rstrip('/')}/api/v1/",
            headers=headers,
            transport=transport,
            follow_redirects=False,
            timeout=65.0,
        )

    async def __aenter__(self) -> Self:
        await self._http.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self._http.__aexit__(exc_type, exc_value, traceback)

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str | int | float | bool | None] | None = None,
        json: object = None,
        content: bytes | None = None,
        data: dict[str, str] | None = None,
        files: list[tuple[str, tuple[str, bytes, str]]] | None = None,
        headers: dict[str, str] | None = None,
        max_bytes: int | None = None,
    ) -> httpx.Response:
        """Выполнить запрос к API; при ошибке вернуть безопасное сообщение."""
        parsed = urlsplit(path)
        decoded = parsed.path
        while (next_decoded := unquote(decoded)) != decoded:
            decoded = next_decoded
        if (
            parsed.scheme
            or parsed.netloc
            or path.startswith("//")
            or "\\" in decoded
            or ".." in decoded.split("/")
        ):
            raise ValueError("Путь должен относиться к API BlaBlaTex")
        for attempt in range(4):
            try:
                request = self._http.build_request(
                    method,
                    path.lstrip("/"),
                    params=params,
                    json=json,
                    content=content,
                    data=data,
                    files=files,
                    headers=headers,
                )
                response = await self._http.send(request, stream=True)
                streamed_response = response
                try:
                    chunks: list[bytes] = []
                    length = 0
                    limit = (
                        max_bytes
                        if response.is_success and max_bytes is not None
                        else 2 * 1024 * 1024
                    )
                    async for chunk in response.aiter_bytes():
                        length += len(chunk)
                        if length > limit:
                            raise APIError("Ответ сервера превышает допустимый размер")
                        chunks.append(chunk)
                    # aiter_bytes() уже декодировал тело, его длину вычислит httpx.
                    response_headers = response.headers.copy()
                    for name in ("content-encoding", "content-length", "transfer-encoding"):
                        response_headers.pop(name, None)
                    response = httpx.Response(
                        response.status_code,
                        headers=response_headers,
                        content=b"".join(chunks),
                        request=request,
                    )
                finally:
                    await streamed_response.aclose()
            except httpx.RequestError:
                raise APIError(
                    "Сервер BlaBlaTex недоступен. Проверьте интернет, VPN и адрес в BLABLATEX_URL."
                ) from None
            if response.is_success:
                return response
            error = self._api_error(response)
            if response.status_code == 429 and error is not None and attempt < 3:
                details = error.get("details")
                delay = details.get("retry_after") if isinstance(details, dict) else None
                if isinstance(delay, int) and not isinstance(delay, bool) and 0 <= delay <= 3600:
                    await asyncio.sleep(delay)
                    continue
            if error is not None:
                raise APIError(error["message"], code=error["code"], status=response.status_code)
            if response.status_code == 403:
                raise APIError(
                    "Сервер BlaBlaTex не пускает через VPN. Включите раздельное "
                    "туннелирование для адреса BlaBlaTex или выключите VPN. "
                    f"Подробнее: {VPN_HELP}"
                )
            raise APIError(
                f"Сервер BlaBlaTex вернул непонятный ответ (HTTP {response.status_code})."
            )
        raise RuntimeError("Недостижимое состояние повтора запроса")

    @staticmethod
    def _api_error(response: httpx.Response) -> dict[str, object] | None:
        try:
            body = response.json()
        except ValueError:
            return None
        if not isinstance(body, dict):
            return None
        error = body.get("error")
        if not isinstance(error, dict):
            return None
        if not isinstance(error.get("code"), str) or not isinstance(error.get("message"), str):
            return None
        return error
