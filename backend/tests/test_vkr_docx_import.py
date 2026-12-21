"""Загрузка, фоновый перенос и повторное выполнение импорта Word."""

import io
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4
from zipfile import ZipFile

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db_sessionmaker
from app.modules.blobs import service as blobs
from app.modules.vkr_imports import tasks
from app.modules.vkr_imports.converter import ConvertedDocx
from app.modules.vkr_imports.models import VkrImport
from app.modules.vkr_imports.router import get_enqueue_import
from tests.helpers import CreateProject, SignUp
from tests.test_bearer_auth import issue_token


def docx(extra: str = "") -> bytes:
    """Минимальный синтетический контейнер для проверки API и подменённого Pandoc."""
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", f"<document>{extra}</document>")
    return buffer.getvalue()


@pytest.fixture
async def imports(create_project: CreateProject) -> str:
    pid = (await create_project("test-vkr"))["id"]
    return f"/api/v1/projects/{pid}/vkr/imports"


@pytest.fixture
def import_queue(app: FastAPI) -> list[UUID]:
    ids: list[UUID] = []

    async def enqueue(import_id: UUID) -> None:
        ids.append(import_id)

    app.dependency_overrides[get_enqueue_import] = lambda: enqueue
    return ids


async def test_docx_worker_keeps_one_draft_and_releases_input(
    user_client: AsyncClient,
    imports: str,
    import_queue: list[UUID],
    app: FastAPI,
    db_session: AsyncSession,
) -> None:
    data = {"request_id": str(uuid4())}
    files = {"file": ("sample.docx", docx())}
    posted = await user_client.post(f"{imports}/docx", files=files, data=data)
    repeated = await user_client.post(f"{imports}/docx", files=files, data=data)
    assert posted.status_code == repeated.status_code == 202, posted.text
    assert posted.json() == repeated.json()
    import_id = UUID(posted.json()["import_id"])
    assert import_queue == [import_id, import_id]
    initial_sha = await db_session.scalar(
        select(VkrImport.input_sha256).where(VkrImport.id == import_id)
    )
    assert initial_sha and initial_sha in await blobs.referenced(db_session, [initial_sha])
    mismatched = await user_client.post(
        f"{imports}/docx",
        data=data,
        files={"file": ("sample.docx", docx("other"))},
    )
    assert mismatched.status_code == 409
    calls: list[bytes] = []

    async def convert(original: bytes, socket_path: Path) -> ConvertedDocx:
        calls.append(original)
        return ConvertedDocx(
            blocks=[
                {"t": "Header", "c": [1, ["one", [], []], [{"t": "Str", "c": "Глава"}]]},
                {
                    "t": "Para",
                    "c": [
                        {"t": "Strong", "c": [{"t": "Str", "c": "Текст"}]},
                        {"t": "Space"},
                        {"t": "Str", "c": "[5]"},
                        {"t": "Math", "c": [{"t": "InlineMath"}, r"\frac{1}{2}"]},
                        {"t": "RawInline", "c": ["latex", r"\input{private}"]},
                    ],
                },
            ]
        )

    sessionmaker = app.dependency_overrides[get_db_sessionmaker]()
    await tasks.run(import_id, sessionmaker, app.state.storage, Path("unused"), convert)
    await tasks.run(import_id, sessionmaker, app.state.storage, Path("unused"), convert)
    assert calls == [docx()]
    response = await user_client.get(f"{imports}/{import_id}")
    report = response.json()["report"]
    assert response.json()["status"] == "ready"
    assert report["chapters"] == [{"chapter_id": "1", "title": "Глава"}]
    assert report["highlights"] == report["formulas"] == 1
    assert report["citations"][0]["state"] == "unresolved"
    assert report["issues"][0]["code"] == "inline_element"
    assert initial_sha not in await blobs.referenced(db_session, [initial_sha])


async def test_docx_validation_and_owner_scope(
    user_client: AsyncClient,
    sign_up: SignUp,
    imports: str,
    import_queue: list[UUID],
) -> None:
    data = {"request_id": str(uuid4())}
    wrong = await user_client.post(
        f"{imports}/docx", files={"file": ("fake.docx", b"text")}, data=data
    )
    assert wrong.status_code == 415
    oversized = await user_client.post(
        f"{imports}/docx",
        files={"file": ("large.docx", b"x" * (22 * 1024 * 1024))},
        data=data,
    )
    assert oversized.status_code == 413
    token = await issue_token(user_client)
    bearer = {"Authorization": f"Bearer {token['token']}"}
    response = await user_client.post(
        f"{imports}/docx",
        files={"file": ("sample.docx", docx())},
        data=data,
        headers=bearer,
    )
    assert response.status_code == 202, response.text
    detail = f"{imports}/{response.json()['import_id']}"
    assert (await user_client.get(detail, headers=bearer)).status_code == 200
    await sign_up("foreign-docx@example.com")
    assert (await user_client.get(detail)).status_code == 404


async def test_docx_worker_recovers_lost_claim_and_purges_expired_upload(
    user_client: AsyncClient,
    imports: str,
    import_queue: list[UUID],
    app: FastAPI,
    db_session: AsyncSession,
) -> None:
    posted = await user_client.post(
        f"{imports}/docx",
        files={"file": ("sample.docx", docx())},
        data={"request_id": str(uuid4())},
    )
    assert posted.status_code == 202
    import_id = UUID(posted.json()["import_id"])
    lost = await tasks.claim(db_session, import_id)
    assert lost is not None
    row = await db_session.get(VkrImport, import_id)
    assert row is not None
    row.available_at = datetime.now(UTC) - timedelta(seconds=1)
    await db_session.commit()
    assert await tasks.claim(db_session, uuid4()) is None
    recovered: list[UUID] = []

    async def enqueue(import_id: UUID) -> None:
        recovered.append(import_id)

    sessionmaker = app.dependency_overrides[get_db_sessionmaker]()
    await tasks.sweep(sessionmaker, enqueue)
    assert recovered == [import_id]
    restarted = await tasks.claim(db_session, import_id)
    assert restarted is not None and restarted.lease_id != lost.lease_id
    await tasks.finish(db_session, app.state.storage, lost, None, None)
    response = await user_client.get(f"{imports}/{import_id}")
    assert response.json()["status"] == "running"
    row = await db_session.get(VkrImport, import_id, populate_existing=True)
    assert row is not None
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await db_session.commit()
    await tasks.sweep(sessionmaker, enqueue)
    assert (await user_client.get(f"{imports}/{import_id}")).status_code == 404
    assert lost.sha256 not in await blobs.referenced(db_session, [lost.sha256])
