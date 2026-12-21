"""Проверки загрузки локальных файлов через MCP и мок API."""

import sys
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
    if sys.platform == "win32":
        monkeypatch.setitem(sys.modules, "blablatex_mcp.windows_files", None)
    else:
        monkeypatch.delattr(local_files.os, "O_NOFOLLOW", raising=False)
    async with Client(module.server) as client:
        for tool, args in (
            ("upload_materials", {"project_id": PROJECT, "paths": ["a.txt"]}),
            ("download_pdf", {"project_id": PROJECT}),
        ):
            result = await client.call_tool(tool, args)
            assert result.is_error
            assert "Безопасная работа с локальными файлами" in result.content[0].text


def test_upload_rejects_secrets_and_escapes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "work"
    root.mkdir()
    monkeypatch.chdir(root)
    (tmp_path / "outside.txt").write_text("secret")
    (root / ".env").write_text("secret")
    (root / "private.key").write_text("secret")
    for path in ("../outside.txt", "~/.ssh/id_rsa", ".env", "private.key"):
        with pytest.raises((ValueError, FileNotFoundError)):
            load_materials([path])


def test_upload_blocks_file_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "work"
    root.mkdir()
    monkeypatch.chdir(root)
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"outside")
    try:
        (root / "link.txt").symlink_to(outside)
    except OSError as exc:
        if sys.platform == "win32" and exc.winerror == 1314:
            pytest.skip("Нет права создавать символические ссылки в Windows")
        raise
    with pytest.raises((ValueError, OSError)):
        load_materials(["link.txt"])


@pytest.mark.skipif(sys.platform != "win32", reason="Имена и ссылки Windows")
def test_windows_materials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    source = tmp_path / "текст.txt"
    source.write_bytes(b"sample")
    assert load_materials([str(source)])[0][1][:2] == (source.name, b"sample")
    (tmp_path / "alias.txt").hardlink_to(source)
    for path in ("alias.txt", "NUL.txt", "data.txt:copy.txt", "dir./file.txt", "C:file.txt"):
        with pytest.raises(ValueError):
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
