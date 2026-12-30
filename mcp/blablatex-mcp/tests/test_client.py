"""REST-клиент проверяется без сети и настоящих токенов."""

import gzip

import httpx
import pytest

from blablatex_mcp.client import APIError, BlaBlaTexClient


@pytest.mark.parametrize("compressed", [False, True], ids=["plain", "gzip"])
async def test_json_response(compressed: bool) -> None:
    body = b'{"ok":true}'
    payload = gzip.compress(body) if compressed else body

    def handle(request: httpx.Request) -> httpx.Response:
        headers = {"Content-Type": "application/json", "Content-Length": str(len(payload))}
        if compressed:
            headers["Content-Encoding"] = "gzip"
        return httpx.Response(200, headers=headers, stream=httpx.ByteStream(payload))

    async with BlaBlaTexClient(transport=httpx.MockTransport(handle)) as client:
        response = await client.request("GET", "profile")

    assert response.json() == {"ok": True}
    assert response.headers["content-type"] == "application/json"
    assert "content-encoding" not in response.headers
    assert response.headers["content-length"] == str(len(body))


async def test_streamed_response_limit() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b"12345"))
    async with BlaBlaTexClient(transport=transport) as client:
        with pytest.raises(APIError, match="превышает"):
            await client.request("GET", "profile", max_bytes=4)


async def test_default_url_and_token_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BLABLATEX_URL", raising=False)
    monkeypatch.setenv("BLABLATEX_TOKEN", "test-token")

    def handle(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://localhost:8765/api/v1/profile"
        assert request.headers["authorization"] == "Bearer test-token"
        return httpx.Response(200, json={"name": "Тест"})

    async with BlaBlaTexClient(transport=httpx.MockTransport(handle)) as client:
        assert (await client.request("GET", "/profile")).json() == {"name": "Тест"}


async def test_custom_url_and_structured_api_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BLABLATEX_URL", "https://example.test")
    monkeypatch.setenv("BLABLATEX_TOKEN", "test-token")

    def handle(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://example.test/api/v1/profile"
        return httpx.Response(401, json={"error": {"code": "unauthorized", "message": "Войдите"}})

    async with BlaBlaTexClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(APIError, match="Войдите") as exc:
            await client.request("GET", "profile")
    assert exc.value.code == "unauthorized"


async def test_non_api_forbidden_explains_vpn() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(403, text="blocked"))
    async with BlaBlaTexClient(transport=transport) as client:
        with pytest.raises(APIError) as exc:
            await client.request("GET", "profile")
    assert "VPN" in str(exc.value)
    assert "раздельное туннелирование" in str(exc.value)
    assert "docs/mcp.md#vpn" in str(exc.value)
    assert "blocked" not in str(exc.value)


async def test_network_error_is_safe() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("secret text", request=request)

    async with BlaBlaTexClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(APIError) as exc:
            await client.request("GET", "profile")
    assert all(
        word in str(exc.value) for word in ("недоступен", "интернет", "VPN", "BLABLATEX_URL")
    )
    assert "secret text" not in str(exc.value)


async def test_rate_limit_waits_and_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    calls = 0

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                429,
                json={
                    "error": {
                        "code": "rate_limited",
                        "message": "Подождите",
                        "details": {"retry_after": 2},
                    }
                },
            )
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr("blablatex_mcp.client.asyncio.sleep", sleep)
    async with BlaBlaTexClient(transport=httpx.MockTransport(handle)) as client:
        assert (await client.request("GET", "profile")).json() == {"ok": True}
    assert calls == 2
    assert sleeps == [2]


async def test_error_never_follows_redirect_or_absolute_path() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(307, headers={"location": "https://attacker.test/"})

    async with BlaBlaTexClient(token="test-token", transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(APIError, match="HTTP 307"):
            await client.request("GET", "profile")
        for path in ("https://attacker.test/", "../secret", "%252e%252e/secret"):
            with pytest.raises(ValueError):
                await client.request("GET", path)
