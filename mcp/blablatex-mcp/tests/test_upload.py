"""Проверки загрузки локальных файлов через MCP и мок API."""

from pathlib import Path

import httpx
import pytest
from mcp import Client

import blablatex_mcp.local_files as local_files
import blablatex_mcp.server as module
from blablatex_mcp.client import BlaBlaTexClient
from blablatex_mcp.local_files import load_materials

PROJECT = "f15a7e25-702b-449a-adb0-deba9d205223"


async def test_missing_security_flags_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(local_files.os, "O_NOFOLLOW", raising=False)
    async with Client(module.server) as client:
        for tool, args in (
            ("upload_materials", {"project_id": PROJECT, "paths": ["a.txt"]}),
            ("download_pdf", {"project_id": PROJECT}),
        ):
            result = await client.call_tool(tool, args)
            assert result.is_error
            assert "недоступна на этой платформе" in result.content[0].text


def test_upload_rejects_secrets_and_escapes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "work"
    root.mkdir()
    monkeypatch.chdir(root)
    (tmp_path / "outside.txt").write_text("secret")
    (root / ".env").write_text("secret")
    (root / "private.key").write_text("secret")
    (root / "link.txt").symlink_to(tmp_path / "outside.txt")
    for path in ("../outside.txt", "~/.ssh/id_rsa", ".env", "private.key", "link.txt"):
        with pytest.raises((ValueError, FileNotFoundError)):
            load_materials([path])


async def test_upload_sends_multipart_via_mcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "code.py").write_text("hello")
    seen = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"items": []})

    monkeypatch.setattr(
        module, "BlaBlaTexClient", lambda: BlaBlaTexClient(transport=httpx.MockTransport(handle))
    )
    async with Client(module.server) as client:
        result = await client.call_tool(
            "upload_materials", {"project_id": PROJECT, "paths": ["code.py"]}
        )
        assert not result.is_error
    request = seen[0]
    assert request.method == "POST"
    assert request.url.path == f"/api/v1/projects/{PROJECT}/upload"
    assert b'name="dir"' in request.content and b"materials" in request.content
    assert b'name="files"; filename="code.py"' in request.content and b"hello" in request.content
