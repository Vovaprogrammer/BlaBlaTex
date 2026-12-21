"""Синтетический Word → изолированный Pandoc → рабочий PDF без LLM."""

import asyncio
import io
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from pdfminer.high_level import extract_text

from app.core.config import BACKEND_DIR, TEMPLATES_DIR
from app.core.db import get_db_sessionmaker
from app.modules.builds.compiler import CompilerClient
from app.modules.templates.registry import load_templates
from app.modules.vkr_imports import tasks
from app.modules.vkr_imports.converter import ConvertedDocx
from app.modules.vkr_imports.router import get_enqueue_import
from tests.build_worker import BuildWorker
from tests.vkr_word import BODY_MARKER, NOTE_MARKER, SOURCE_DOI, SUBHEADING, TABLE_MARKER, make_docx

# На Windows сокет находится в контейнере. Клиент запускается там через штатный compose exec.
POST_TO_SOCKET = """\
import http.client
import socket
import sys

with socket.socket(socket.AF_UNIX) as channel:
    channel.settimeout(65)
    channel.connect("/run/docx/converter.sock")
    connection = http.client.HTTPConnection("docx-converter", timeout=65)
    connection.sock = channel
    connection.request("POST", "/convert", body=sys.stdin.buffer.read())
    response = connection.getresponse()
    if response.status != 200:
        sys.exit(f"Converter status: {response.status}")
    sys.stdout.buffer.write(response.read())
"""


async def convert_in_compose(data: bytes, _socket_path: Path) -> ConvertedDocx:
    process = await asyncio.create_subprocess_exec(
        "docker",
        "compose",
        "exec",
        "-T",
        "docx-converter",
        "python",
        "-c",
        POST_TO_SOCKET,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=BACKEND_DIR.parent,
    )
    try:
        async with asyncio.timeout(75):
            stdout, stderr = await process.communicate(data)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    assert process.returncode == 0, stderr.decode("utf-8", errors="replace")
    return ConvertedDocx.model_validate_json(stdout)


@pytest.mark.compiler
async def test_word_import_reaches_pdf_without_llm(
    app: FastAPI,
    user_client: AsyncClient,
    compiler: CompilerClient,
    build_worker: BuildWorker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app.state.settings, "templates_dir", TEMPLATES_DIR)
    monkeypatch.setattr(app.state, "templates", load_templates(TEMPLATES_DIR))
    queue: list[UUID] = []

    async def enqueue(import_id: UUID) -> None:
        queue.append(import_id)

    app.dependency_overrides[get_enqueue_import] = lambda: enqueue
    created = await user_client.post(
        "/api/v1/projects",
        json={"title": "Синтетический импорт Word", "template_slug": "mtuci-vkr", "fields": {}},
    )
    assert created.status_code == 201, created.text
    project_url = f"/api/v1/projects/{created.json()['id']}"
    imports = f"{project_url}/vkr/imports"
    added_source = await user_client.post(
        f"{project_url}/vkr/sources",
        json={
            "source": {
                "method": "manual",
                "record": {
                    "kind": "article",
                    "title": "Синтетический источник",
                    "authors": ["А. Пример"],
                    "publication": "Проверка импорта",
                    "year": 2026,
                    "doi": SOURCE_DOI,
                },
            }
        },
    )
    assert added_source.status_code == 200, added_source.text
    cite_key = added_source.json()["cite_key"]

    uploaded = await user_client.post(
        f"{imports}/docx",
        data={"request_id": str(uuid4())},
        files={"file": ("sample.docx", make_docx())},
    )
    assert uploaded.status_code == 202, uploaded.text
    [import_id] = queue
    assert str(import_id) == uploaded.json()["import_id"]
    await tasks.run(
        import_id,
        app.dependency_overrides[get_db_sessionmaker](),
        app.state.storage,
        app.state.settings.docx_converter_socket,
        convert_docx=convert_in_compose,
    )

    imported_url = f"{imports}/{import_id}"
    converted = await user_client.get(imported_url)
    assert converted.status_code == 200, converted.text
    detail = converted.json()
    assert detail["status"] == "ready", converted.text
    report = detail["report"]
    assert len(report["chapters"]) == 2, report
    assert report["paragraphs"] >= 2 and report["highlights"] >= 1, report
    assert report["lists"] == report["footnotes"] == report["tables"] == report["formulas"] == 1
    assert report["illustrations"] == 2, report
    assert any(issue["code"] == "drawing" for issue in report["issues"]), report

    preview = await user_client.post(
        f"{imported_url}/previews",
        json={"mode": "whole_thesis", "citations": [{"number": 5, "cite_key": cite_key}]},
    )
    assert preview.status_code == 201, preview.text
    preview_data = preview.json()
    assert {image["mime"] for image in preview_data["images"]} == {"image/png", "image/jpeg"}
    citations = {item["number"]: item for item in preview_data["citations"]}
    assert citations[5]["state"] == "confirmed" and citations[5]["cite_key"] == cite_key
    assert citations[9]["state"] == "unresolved" and citations[9]["cite_key"] is None
    applied = await user_client.put(
        f"{imported_url}/apply", json={"preview_id": preview_data["preview_id"]}
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["changeset_id"]

    build_worker.compiler = compiler
    queued = await user_client.post(f"{project_url}/builds")
    assert queued.status_code == 202, queued.text
    await build_worker.run()
    build_url = f"/api/v1/builds/{queued.json()['id']}"
    result = await user_client.get(build_url)
    assert result.json()["status"] == "ok", result.text
    pdf = await user_client.get(f"{build_url}/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    text = " ".join(extract_text(io.BytesIO(pdf.content)).split())
    for marker in (BODY_MARKER, SUBHEADING, NOTE_MARKER, TABLE_MARKER):
        assert marker in text, marker
    assert "[9]" in text
    assert "??" not in text
