"""Длинные ответы не теряют данные даже при чтении через MCP SDK."""

import json

import httpx
import pytest
from mcp import Client

import blablatex_mcp.server as module
from blablatex_mcp.client import BlaBlaTexClient
from blablatex_mcp.local_files import InputError
from blablatex_mcp.responses import MAX_CACHED_RESULTS, MAX_RESPONSE_BYTES, ResultPages

PROJECT = "f15a7e25-702b-449a-adb0-deba9d205223"
BUILD = "9d24be1e-86f7-4e65-aed9-38c9c8850d41"


async def test_template_guide_preserves_macros_after_old_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    guide = {
        "ai_rules": "Правило оформления отчёта. " * 250,
        "macros": [{"usage": r"\begin{bbttable}{caption}{label}"}],
    }
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=guide))
    monkeypatch.setattr(module, "BlaBlaTexClient", lambda: BlaBlaTexClient(transport=transport))
    async with Client(module.server) as client:
        result = await client.call_tool("get_template_guide", {"project_id": PROJECT})
    assert not result.is_error
    output = result.content[0].text
    assert len(output) > 5000
    assert json.loads(output) == guide


@pytest.mark.parametrize("tool", ["compile", "run_checks", "list_files", "get_template_guide"])
async def test_long_tool_result_can_be_read_without_repeating_request(
    monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    body = 'Ошибка \\LaTeX: "текст"\n' * 1800 + "конец"
    payload = {
        "id": BUILD,
        "status": "error",
        "errors": [{"context": body, "message": "Ошибка сборки"}],
    }
    requests: list[tuple[str, str]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, request.url.path))
        if request.url.path.endswith("/builds"):
            return httpx.Response(202, json={"id": BUILD, "status": "queued"})
        return httpx.Response(200, json=payload)

    transport = httpx.MockTransport(handle)
    monkeypatch.setattr(module, "BlaBlaTexClient", lambda: BlaBlaTexClient(transport=transport))
    monkeypatch.setattr(module, "result_pages", ResultPages())
    async with Client(module.server) as client:
        result = await client.call_tool(tool, {"project_id": PROJECT})
        assert not result.is_error
        initial = json.loads(result.content[0].text)
        assert initial["offset"] == 0 and initial["truncated"]
        result_id = initial["result_id"]
        parts: list[str] = []
        offset = 0
        while True:
            assert len(result.content[0].text.encode("utf-8")) <= MAX_RESPONSE_BYTES
            page = json.loads(result.content[0].text)
            assert page["result_id"] == result_id and page["offset"] == offset
            parts.append(page["content"])
            if page["next_offset"] is None:
                assert not page["truncated"]
                break
            assert page["next_offset"] == offset + len(page["content"])
            offset = page["next_offset"]
            result = await client.call_tool(
                "read_result", {"result_id": result_id, "offset": offset}
            )
            assert not result.is_error
        assert json.loads("".join(parts)) == payload
        invalid = await client.call_tool("read_result", {"result_id": result_id, "offset": -1})
        assert invalid.is_error and "Смещение" in invalid.content[0].text
        unknown = await client.call_tool("read_result", {"result_id": "unknown", "offset": 0})
        assert unknown.is_error and "недоступен" in unknown.content[0].text

    assert len(requests) == (2 if tool == "compile" else 1)


def test_result_cache_is_bounded_and_eviction_is_explicit() -> None:
    pages = ResultPages()
    result_ids = [
        json.loads(pages.encode({"content": "x" * (MAX_RESPONSE_BYTES + index)}))["result_id"]
        for index in range(MAX_CACHED_RESULTS + 1)
    ]
    with pytest.raises(InputError, match="недоступен"):
        pages.page(result_ids[0], 0)
    assert json.loads(pages.page(result_ids[-1], 0))["truncated"]
