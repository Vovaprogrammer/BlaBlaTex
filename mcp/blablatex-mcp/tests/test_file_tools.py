"""Проверки файлов и сборки через настоящий MCP SDK и мок API."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from mcp import Client

import blablatex_mcp.client as api
import blablatex_mcp.server as module
from blablatex_mcp.client import BlaBlaTexClient

PROJECT = "f15a7e25-702b-449a-adb0-deba9d205223"
BUILD = "9d24be1e-86f7-4e65-aed9-38c9c8850d41"


async def test_read_long_line_in_resumable_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    text = ('A\\n\\t"Б' * 3000) + "конец"
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, text=text, headers={"etag": '"1"'})
    )
    monkeypatch.setattr(module, "BlaBlaTexClient", lambda: BlaBlaTexClient(transport=transport))
    parts: list[str] = []
    offset = 0
    async with Client(module.server) as client:
        while True:
            result = await client.call_tool(
                "read_file",
                {"project_id": PROJECT, "path": "a.tex", "offset": offset, "expected_etag": '"1"'},
            )
            assert not result.is_error
            assert len(result.content[0].text) < 5000
            page = json.loads(result.content[0].text)
            parts.append(page["content"])
            if page["next_offset"] is None:
                assert not page["truncated"]
                break
            assert page["truncated"] and page["next_offset"] > offset
            offset = page["next_offset"]
    assert "".join(parts) == text


async def test_read_version_and_lf_semantics(monkeypatch: pytest.MonkeyPatch) -> None:
    responses = iter(
        [
            httpx.Response(200, text="a\u2028b\u0085c\rd\nend", headers={"etag": '"1"'}),
            httpx.Response(200, text="changed", headers={"etag": '"2"'}),
        ]
    )
    monkeypatch.setattr(
        module,
        "BlaBlaTexClient",
        lambda: BlaBlaTexClient(transport=httpx.MockTransport(lambda request: next(responses))),
    )
    async with Client(module.server) as client:
        first = await client.call_tool(
            "read_file", {"project_id": PROJECT, "path": "a.tex", "end": 1}
        )
        body = json.loads(first.content[0].text)
        assert body["content"] == "a\u2028b\u0085c\rd\n"
        assert body["etag"] == '"1"' and body["total_lines"] == 2
        changed = await client.call_tool(
            "read_file",
            {"project_id": PROJECT, "path": "a.tex", "offset": 1, "expected_etag": body["etag"]},
        )
        assert changed.is_error and "Файл изменился" in changed.content[0].text
        too_large = await client.call_tool(
            "read_file", {"project_id": PROJECT, "path": "a.tex", "end": 10**1000}
        )
        assert too_large.is_error


async def test_edit_reloads_on_conflict(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str | None, bytes]] = []
    reads = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal reads
        calls.append((request.method, request.headers.get("if-match"), request.content))
        assert request.url.path == f"/api/v1/projects/{PROJECT}/files/sections/goal.tex"
        if request.method == "GET":
            reads += 1
            return httpx.Response(
                200,
                text="before target" if reads == 1 else "changed target",
                headers={"etag": f'"{reads}"'},
            )
        if reads == 1:
            return httpx.Response(
                412, json={"error": {"code": "file_conflict", "message": "conflict"}}
            )
        return httpx.Response(200, json={"path": "sections/goal.tex"})

    monkeypatch.setattr(
        module, "BlaBlaTexClient", lambda: BlaBlaTexClient(transport=httpx.MockTransport(handle))
    )
    async with Client(module.server) as client:
        result = await client.call_tool(
            "edit_file",
            {"project_id": PROJECT, "path": "sections/goal.tex", "old": "target", "new": "new"},
        )
        assert not result.is_error
    assert calls == [
        ("GET", None, b""),
        ("PUT", '"1"', b"before new"),
        ("GET", None, b""),
        ("PUT", '"2"', b"changed new"),
    ]


async def test_edit_rejects_overlapping_matches(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        return httpx.Response(200, text="aaa", headers={"etag": '"1"'})

    monkeypatch.setattr(
        module, "BlaBlaTexClient", lambda: BlaBlaTexClient(transport=httpx.MockTransport(handle))
    )
    async with Client(module.server) as client:
        result = await client.call_tool(
            "edit_file", {"project_id": PROJECT, "path": "a.tex", "old": "aa", "new": "b"}
        )
        assert result.is_error
    assert calls == ["GET"]


@pytest.mark.parametrize("limited_method", ["POST", "GET"])
async def test_compile_timeout_includes_retries(
    monkeypatch: pytest.MonkeyPatch, limited_method: str
) -> None:
    calls: list[str] = []
    budgets: list[float] = []
    timer = asyncio.timeout(None)

    def timeout(seconds: float) -> asyncio.Timeout:
        budgets.append(seconds)
        return timer

    async def sleep(delay: float) -> None:
        assert delay == 500
        # Имитируем истечение общего срока прямо во время ожидания повтора.
        timer.reschedule(asyncio.get_running_loop().time())
        await asyncio.sleep(0)

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        if request.method != limited_method:
            return httpx.Response(202, json={"id": BUILD, "status": "queued"})
        error = {"code": "rate_limited", "message": "Подождите", "details": {"retry_after": 500}}
        return httpx.Response(429, json={"error": error})

    monkeypatch.setattr(module, "asyncio", SimpleNamespace(timeout=timeout))
    monkeypatch.setattr(api, "asyncio", SimpleNamespace(sleep=sleep))
    monkeypatch.setattr(
        module, "BlaBlaTexClient", lambda: BlaBlaTexClient(transport=httpx.MockTransport(handle))
    )
    async with Client(module.server) as client:
        result = await client.call_tool("compile", {"project_id": PROJECT})
    assert budgets == [120]
    assert timer.expired()
    if limited_method == "POST":
        assert calls == ["POST"]
        assert result.is_error
        assert "Не удалось подтвердить запуск сборки" in result.content[0].text
    else:
        assert calls == ["POST", "GET"]
        assert not result.is_error
        assert json.loads(result.content[0].text) == {
            "id": BUILD,
            "status": "pending",
            "message": "Сборка ещё выполняется",
        }


async def test_compile_checks_and_file_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str, str]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, request.url.query.decode()))
        if request.url.path.endswith("/builds"):
            return httpx.Response(202, json={"id": BUILD, "status": "queued"})
        if request.url.path == f"/api/v1/builds/{BUILD}":
            return httpx.Response(200, json={"id": BUILD, "status": "ok"})
        if request.url.path.endswith(".tex") and request.method == "GET":
            return httpx.Response(200, text="first\nsecond\nthird\n")
        return httpx.Response(200, json={"items": []})

    monkeypatch.setattr(
        module, "BlaBlaTexClient", lambda: BlaBlaTexClient(transport=httpx.MockTransport(handle))
    )
    async with Client(module.server) as client:
        for name, args in [
            ("list_files", {"project_id": PROJECT}),
            ("read_file", {"project_id": PROJECT, "path": "a.tex", "start": 2, "end": 2}),
            ("write_file", {"project_id": PROJECT, "path": "a.tex", "content": "x"}),
            ("compile", {"project_id": PROJECT}),
            ("run_checks", {"project_id": PROJECT}),
        ]:
            result = await client.call_tool(name, args)
            assert not result.is_error, result
            if name == "read_file":
                assert "second" in result.content[0].text and "first" not in result.content[0].text
    assert ("GET", f"/api/v1/builds/{BUILD}", "wait=60") in calls
    assert ("POST", f"/api/v1/projects/{PROJECT}/checks", "wait=60") in calls
