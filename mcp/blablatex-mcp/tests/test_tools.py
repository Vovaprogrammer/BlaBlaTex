"""Проверки инструментов через MCP SDK и мок HTTP API."""

import json

import httpx
import pytest
from mcp import Client

import blablatex_mcp.server as module
from blablatex_mcp.client import BlaBlaTexClient

PROJECT = "f15a7e25-702b-449a-adb0-deba9d205223"


async def test_project_tools_use_rest_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, str, object]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        seen.append((request.method, request.url.path, body))
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(
        module, "BlaBlaTexClient", lambda: BlaBlaTexClient(transport=httpx.MockTransport(handle))
    )
    async with Client(module.server) as client:
        for name in ("get_profile", "list_templates", "list_projects"):
            assert not (await client.call_tool(name, {})).is_error
        assert not (
            await client.call_tool(
                "create_project",
                {"template": "lab", "title": "Работа", "fields": {"lab_number": 3}},
            )
        ).is_error
        assert not (await client.call_tool("get_template_guide", {"project_id": PROJECT})).is_error
    assert seen == [
        ("GET", "/api/v1/profile", None),
        ("GET", "/api/v1/templates", None),
        ("GET", "/api/v1/projects", None),
        (
            "POST",
            "/api/v1/projects",
            {"title": "Работа", "template_slug": "lab", "fields": {"lab_number": 3}},
        ),
        ("GET", f"/api/v1/projects/{PROJECT}/template-guide", None),
    ]
