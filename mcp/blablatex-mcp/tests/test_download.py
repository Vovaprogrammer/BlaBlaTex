"""Проверка безопасного сохранения PDF через MCP."""

import sys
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
        if request.url.path == f"/api/v1/projects/{PROJECT}":
            return httpx.Response(200, json={"title": "ЛР 1 / Сортировка"})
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
        target = tmp_path / "reports" / "лр-1-сортировка.pdf"
        assert target.read_bytes() == b"%PDF-test"
        assert (await client.call_tool("download_pdf", args)).is_error
        target.write_bytes(b"original")
        assert not (await client.call_tool("download_pdf", {**args, "overwrite": True})).is_error
        assert target.read_bytes() == b"%PDF-test"
        assert (await client.call_tool("download_pdf", {**args, "path": "../bad.pdf"})).is_error
        await client.call_tool("download_pdf", {**args, "path": "reports/custom.pdf"})
        assert (tmp_path / "reports" / "custom.pdf").read_bytes() == b"%PDF-test"
    assert calls[:3] == [
        (f"/api/v1/projects/{PROJECT}", ""),
        (f"/api/v1/projects/{PROJECT}/builds/latest", "status=ok"),
        (f"/api/v1/builds/{BUILD}/pdf", ""),
    ]
    assert calls[-2:] == calls[1:3]


def test_save_pdf_blocks_symlink_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from blablatex_mcp.local_files import save_pdf

    work = tmp_path / "work"
    outside = tmp_path / "outside"
    work.mkdir()
    outside.mkdir()
    try:
        (work / "reports").symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        if sys.platform == "win32" and exc.winerror == 1314:
            pytest.skip("Нет права создавать символические ссылки в Windows")
        raise
    monkeypatch.chdir(work)
    with pytest.raises(OSError):
        save_pdf("reports/a.pdf", b"%PDF", False)
    assert not (outside / "a.pdf").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Точки соединения Windows")
def test_junction_blocks_both_transfers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import _winapi

    from blablatex_mcp.local_files import load_materials, save_pdf

    work = tmp_path / "work"
    outside = tmp_path / "outside"
    work.mkdir()
    outside.mkdir()
    (outside / "data.txt").write_bytes(b"outside")
    (outside / "report.pdf").write_bytes(b"original")
    _winapi.CreateJunction(str(outside), str(work / "link"))
    monkeypatch.chdir(work)
    with pytest.raises(OSError):
        load_materials(["link/data.txt"])
    with pytest.raises(OSError):
        save_pdf("link/report.pdf", b"new", True)
    assert (outside / "report.pdf").read_bytes() == b"original"


async def test_transfer_over_stdio(tmp_path: Path) -> None:
    """Реальный дочерний MCP и локальный HTTP-сервер с синтетическими данными."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    uploaded = []
    pdf = b"%PDF-1.4\n%\xff\xfe\n%%EOF\n"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def respond(self, content: bytes, mime: str = "application/json") -> None:
            self.send_response(200)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Content-Type", mime)
            self.end_headers()
            self.wfile.write(content)

        def do_POST(self) -> None:
            assert self.path == f"/api/v1/projects/{PROJECT}/upload"
            uploaded.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.respond(b'{"items":[]}')

        def do_GET(self) -> None:
            if self.path == f"/api/v1/projects/{PROJECT}/builds/latest?status=ok":
                self.respond(f'{{"id":"{BUILD}","status":"ok"}}'.encode())
            else:
                assert self.path == f"/api/v1/builds/{BUILD}/pdf"
                self.respond(pdf, "application/pdf")

    path = tmp_path / "input" / "data.txt"
    path.parent.mkdir()
    path.write_bytes(b"sample-input-191")
    output = tmp_path / "reports" / "отчёт.pdf"
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as http:
        worker = threading.Thread(target=http.serve_forever, daemon=True)
        worker.start()
        params = StdioServerParameters(
            command=sys.executable,
            args=["-c", "from blablatex_mcp.server import main; main()"],
            cwd=tmp_path,
            env={"BLABLATEX_URL": f"http://127.0.0.1:{http.server_port}", "PYTHONUTF8": "1"},
        )
        try:
            async with stdio_client(params) as (reader, writer):
                async with ClientSession(reader, writer) as session:
                    await session.initialize()
                    upload = {"project_id": PROJECT, "paths": ["input/data.txt"]}
                    result = await session.call_tool("upload_materials", upload)
                    assert not result.is_error, result.content
                    assert len(uploaded) == 1 and path.read_bytes() in uploaded[0]
                    args = {"project_id": PROJECT, "path": "reports/отчёт.pdf"}
                    result = await session.call_tool("download_pdf", args)
                    assert not result.is_error, result.content
                    assert output.read_bytes() == pdf
                    output.write_bytes(b"original")
                    assert (await session.call_tool("download_pdf", args)).is_error
                    assert output.read_bytes() == b"original"
                    assert list(output.parent.iterdir()) == [output]
        finally:
            http.shutdown()
            worker.join(timeout=3)


@pytest.mark.skipif(sys.platform != "win32", reason="Блокировка каталогов Windows")
@pytest.mark.parametrize("create", [False, True])
def test_windows_pins_parent_until_transfer_finishes(tmp_path: Path, create: bool) -> None:
    from blablatex_mcp.windows_files import _parents

    folder = tmp_path / "input"
    folder.mkdir()
    moved = tmp_path / "moved"
    with _parents(tmp_path, Path("input/data.txt"), create=create):
        with pytest.raises(PermissionError):
            folder.rename(moved)
    folder.rename(moved)
    assert moved.is_dir()


def test_missing_parent_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from blablatex_mcp.local_files import load_materials

    monkeypatch.chdir(tmp_path)
    with pytest.raises(FileNotFoundError):
        load_materials(["absent/data.txt"])


def test_pdf_publish_is_exclusive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from blablatex_mcp.local_files import save_pdf

    monkeypatch.chdir(tmp_path)
    name = "reports/вложенные/report.pdf"
    assert save_pdf(name, b"first", False) == name
    with pytest.raises(FileExistsError):
        save_pdf(name, b"second", False)
    target = tmp_path / name
    assert target.read_bytes() == b"first"
    assert list(target.parent.iterdir()) == [target]
    save_pdf(name, b"third", True)
    assert target.read_bytes() == b"third"


@pytest.mark.skipif(sys.platform != "win32", reason="Короткие имена NTFS")
def test_windows_working_directory_alias(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import win32api

    from blablatex_mcp.local_files import save_pdf

    folder = tmp_path / "long working directory"
    folder.mkdir()
    # На томах без имён 8.3 Windows вернёт исходное длинное имя.
    monkeypatch.chdir(win32api.GetShortPathName(str(folder)))
    save_pdf("report.pdf", b"sample", False)
    assert (folder / "report.pdf").read_bytes() == b"sample"
