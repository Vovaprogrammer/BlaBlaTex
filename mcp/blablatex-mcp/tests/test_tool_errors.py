"""Безопасные ошибки доходят до модели через настоящий MCP SDK."""

import sys
from pathlib import Path

import httpx
import pytest
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

import blablatex_mcp.server as module
from blablatex_mcp.client import BlaBlaTexClient

PROJECT = "f15a7e25-702b-449a-adb0-deba9d205223"


async def test_invalid_url_is_sanitized_in_stdio_and_logs(tmp_path: Path) -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-c", "from blablatex_mcp.server import main; main()"],
        env={"BLABLATEX_URL": "http://localhost:DEMO_SECRET"},
    )
    log_path = tmp_path / "stderr.txt"
    with log_path.open("w+", encoding="utf-8") as log:
        async with Client(stdio_client(params, errlog=log)) as client:
            result = await client.call_tool("get_profile", {})
    output = log_path.read_text(encoding="utf-8")
    assert result.is_error and "BLABLATEX_URL" in result.content[0].text
    assert "DEMO_SECRET" not in result.content[0].text
    assert "DEMO_SECRET" not in output and "Traceback" not in output


async def test_httpx_does_not_log_paths_or_query_in_stdio(tmp_path: Path) -> None:
    script = """
import httpx
import blablatex_mcp.server as server
from blablatex_mcp.client import BlaBlaTexClient
class MockClient(BlaBlaTexClient):
    def __init__(self):
        transport = httpx.MockTransport(lambda request: httpx.Response(200, text="ok"))
        super().__init__(transport=transport)
    async def request(self, method, path, **kwargs):
        kwargs["params"] = {"private": "SYNTHETIC_PRIVATE_QUERY"}
        return await super().request(method, path, **kwargs)
server.BlaBlaTexClient = MockClient
server.main()
"""
    params = StdioServerParameters(command=sys.executable, args=["-c", script])
    log_path = tmp_path / "stderr.txt"
    with log_path.open("w+", encoding="utf-8") as log:
        async with Client(stdio_client(params, errlog=log)) as client:
            result = await client.call_tool(
                "read_file", {"project_id": PROJECT, "path": "SYNTHETIC_PRIVATE.tex"}
            )
    assert not result.is_error
    output = log_path.read_text(encoding="utf-8")
    assert "SYNTHETIC_PRIVATE" not in output


@pytest.mark.parametrize(
    "kind, expected",
    [
        ("auth", "Авторизуйтесь"),
        ("vpn", "раздельное туннелирование"),
        ("network", "Сервер BlaBlaTex недоступен"),
    ],
)
async def test_safe_api_errors_reach_mcp(
    monkeypatch: pytest.MonkeyPatch, kind: str, expected: str
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if kind == "auth":
            return httpx.Response(
                401, json={"error": {"code": "unauthorized", "message": expected}}
            )
        if kind == "vpn":
            return httpx.Response(403, text="private page contents")
        raise httpx.ConnectError("private transport detail", request=request)

    monkeypatch.setattr(
        module, "BlaBlaTexClient", lambda: BlaBlaTexClient(transport=httpx.MockTransport(handle))
    )
    async with Client(module.server) as client:
        result = await client.call_tool("get_profile", {})
    assert result.is_error
    assert expected in result.content[0].text
    assert "private" not in result.content[0].text


async def test_api_message_is_not_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            401, json={"error": {"code": "unauthorized", "message": "DEMO_PRIVATE_MESSAGE"}}
        )
    )
    monkeypatch.setattr(module, "BlaBlaTexClient", lambda: BlaBlaTexClient(transport=transport))
    async with Client(module.server) as client:
        result = await client.call_tool("get_profile", {})
    assert "DEMO_PRIVATE_MESSAGE" in result.content[0].text
    assert "DEMO_PRIVATE_MESSAGE" not in caplog.text


async def test_conflict_and_path_errors_reach_mcp(monkeypatch: pytest.MonkeyPatch) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, text="old", headers={"etag": '"1"'})
        return httpx.Response(
            412, json={"error": {"code": "file_conflict", "message": "Файл изменился"}}
        )

    monkeypatch.setattr(
        module, "BlaBlaTexClient", lambda: BlaBlaTexClient(transport=httpx.MockTransport(handle))
    )
    async with Client(module.server) as client:
        conflict = await client.call_tool(
            "edit_file", {"project_id": PROJECT, "path": "a.tex", "old": "old", "new": "new"}
        )
        bad_path = await client.call_tool("read_file", {"project_id": PROJECT, "path": "../secret"})
    assert conflict.is_error and "Файл изменился" in conflict.content[0].text
    assert bad_path.is_error and "Недопустимый путь файла" in bad_path.content[0].text
