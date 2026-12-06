"""Проверка безопасного сохранения PDF через MCP."""

from pathlib import Path

import httpx
import pytest
from mcp import Client

import blablatex_mcp.server as module
from blablatex_mcp.client import BlaBlaTexClient

PROJECT = "f15a7e25-702b-449a-adb0-deba9d205223"
BUILD = "9d24be1e-86f7-4e65-aed9-38c9c8850d41"


async def test_download_and_no_overwrite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    calls: list[tuple[str, str]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.path, request.url.query.decode()))
        if request.url.path.endswith("latest"):
            return httpx.Response(200, json={"id": BUILD, "status": "ok"})
        return httpx.Response(
            200, content=b"%PDF-test", headers={"content-type": "application/pdf"}
        )

    monkeypatch.setattr(
        module, "BlaBlaTexClient", lambda: BlaBlaTexClient(transport=httpx.MockTransport(handle))
    )
    async with Client(module.server) as client:
        args = {"project_id": PROJECT}
        assert not (await client.call_tool("download_pdf", args)).is_error
        target = tmp_path / "reports" / f"{PROJECT}.pdf"
        assert target.read_bytes() == b"%PDF-test"
        assert (await client.call_tool("download_pdf", args)).is_error
        target.write_bytes(b"original")
        assert not (await client.call_tool("download_pdf", {**args, "overwrite": True})).is_error
        assert target.read_bytes() == b"%PDF-test"
        assert (await client.call_tool("download_pdf", {**args, "path": "../bad.pdf"})).is_error
    assert calls[0] == (f"/api/v1/projects/{PROJECT}/builds/latest", "status=ok")
    assert calls[1] == (f"/api/v1/builds/{BUILD}/pdf", "")


def test_save_pdf_blocks_symlink_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from blablatex_mcp.local_files import save_pdf

    work = tmp_path / "work"
    outside = tmp_path / "outside"
    work.mkdir()
    outside.mkdir()
    (work / "reports").symlink_to(outside, target_is_directory=True)
    monkeypatch.chdir(work)
    with pytest.raises(OSError):
        save_pdf("reports/a.pdf", b"%PDF", False)
    assert not (outside / "a.pdf").exists()
