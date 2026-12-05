"""Подписанные сканы ВКР через API и ссылки на их содержимое."""

import asyncio
import hashlib
from collections.abc import AsyncIterator
from typing import BinaryIO
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import blob_locks
from app.core.errors import AppError, ErrorCode
from app.core.storage import Storage
from app.modules.projects import service
from app.modules.projects.models import Project, VkrScan
from tests.file_samples import JPEG, PDF, PNG
from tests.helpers import STUDENT_EMAIL, TEST_TEMPLATES, CreateProject, SignIn, SignUp
from tests.test_account_delete import delete_account
from tests.test_bearer_auth import issue_token, use_token

PROJECTS = "/api/v1/projects"


@pytest.fixture
async def vkr_url(user_client: AsyncClient, create_project: CreateProject) -> str:
    project = await create_project("test-vkr")
    return f"{PROJECTS}/{project['id']}"


async def put_scan(client: AsyncClient, url: str, filename: str, content: bytes) -> Response:
    return await client.put(url, files={"file": (filename, content, "text/plain")})


async def test_scan_upload_replace_download_and_delete(
    app: FastAPI, user_client: AsyncClient, vkr_url: str
) -> None:
    scans = f"{vkr_url}/vkr/scans"
    url = f"{scans}/title"
    storage: Storage = app.state.storage
    original = await put_scan(user_client, url, "Титул.pdf", PDF)
    assert original.status_code == 200, original.text
    assert original.json() | {"updated_at": None} == {
        "slot": "title",
        "filename": "Титул.pdf",
        "mime": "application/pdf",
        "size": len(PDF),
        "updated_at": None,
    }
    assert (await user_client.get(scans)).json() == {"items": [original.json()]}
    assert all(
        item["mime"] != "application/pdf"
        for item in (await user_client.get(f"{vkr_url}/tree")).json()["items"]
    )

    resource = await user_client.get(url)
    assert resource.content == PDF
    assert resource.headers["content-type"] == "application/pdf"
    assert resource.headers["content-disposition"].startswith("attachment;")
    assert "filename*=UTF-8''" in resource.headers["content-disposition"]
    assert resource.headers["cache-control"] == "no-store"
    assert resource.headers["x-content-type-options"] == "nosniff"

    replacement = await put_scan(user_client, url, "Титул.png", PNG)
    assert replacement.status_code == 200, replacement.text
    assert (await user_client.get(url)).content == PNG
    assert not await storage.exists(hashlib.sha256(PDF).hexdigest())
    assert (await user_client.delete(url)).status_code == 204
    assert (await user_client.delete(url)).status_code == 204
    assert (await user_client.get(url)).status_code == 404
    assert (await user_client.get(scans)).json() == {"items": []}
    assert not await storage.exists(hashlib.sha256(PNG).hexdigest())


@pytest.mark.parametrize(
    ("filename", "content", "status"),
    [
        ("file.pdf", PNG, 415),
        ("file.txt", PDF, 415),
        ("file.pdf", b"", 422),
        ("sub/file.pdf", PDF, 422),
    ],
)
async def test_invalid_scan_does_not_replace_saved_one(
    user_client: AsyncClient, vkr_url: str, filename: str, content: bytes, status: int
) -> None:
    url = f"{vkr_url}/vkr/scans/assignment"
    before = await put_scan(user_client, url, "Задание.pdf", PDF)
    assert before.status_code == 200

    rejected = await put_scan(user_client, url, filename, content)

    assert rejected.status_code == status, rejected.text
    assert (await user_client.get(url)).content == PDF


async def test_scan_accepts_one_part_and_enforces_file_size(
    user_client: AsyncClient, vkr_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"{vkr_url}/vkr/scans/review"
    monkeypatch.setattr(service, "UPLOAD_FILE_MAX_BYTES", len(JPEG))
    assert (await put_scan(user_client, url, "review.jpeg", JPEG)).status_code == 200
    oversized = await put_scan(user_client, url, "review.jpeg", JPEG + b"x")
    assert oversized.status_code == 413
    assert oversized.json()["error"]["code"] == "payload_too_large"
    duplicate = await user_client.put(
        url, files=[("file", ("a.jpg", JPEG)), ("file", ("b.jpg", JPEG))]
    )
    assert duplicate.status_code == 422


async def test_scan_and_files_use_one_limit_and_replacement_counts_the_difference(
    user_client: AsyncClient, vkr_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = await user_client.get(f"{vkr_url}/tree")
    used = sum(item["size"] for item in tree.json()["items"])
    monkeypatch.setattr(service, "PROJECT_MAX_BYTES", used + len(PDF) + 10)
    upload_url = f"{vkr_url}/upload"
    scan_url = f"{vkr_url}/vkr/scans/title"
    assert (
        await user_client.post(upload_url, files={"files": ("notes.txt", b"12345")})
    ).status_code == 200
    assert (await put_scan(user_client, scan_url, "title.pdf", PDF)).status_code == 200
    assert (await put_scan(user_client, scan_url, "new.pdf", PDF + b"12345")).status_code == 200
    assert (
        await user_client.post(upload_url, files={"files": ("more.txt", b"X")})
    ).status_code == 413
    assert (await put_scan(user_client, scan_url, "large.pdf", PDF + b"123456")).status_code == 413
    assert (await user_client.get(scan_url)).content == PDF + b"12345"


async def test_parallel_scans_cannot_exceed_one_project_limit(
    live_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = {"title": "ВКР", "template_slug": "test-vkr", "fields": TEST_TEMPLATES["test-vkr"]}
    created = await live_client.post(PROJECTS, json=body)
    assert created.status_code == 201
    project = f"{PROJECTS}/{created.json()['id']}"
    used = sum(item["size"] for item in (await live_client.get(f"{project}/tree")).json()["items"])
    monkeypatch.setattr(service, "PROJECT_MAX_BYTES", used + len(PDF))
    scans = f"{project}/vkr/scans"

    responses = await asyncio.gather(
        put_scan(live_client, f"{scans}/title", "title.pdf", PDF),
        put_scan(live_client, f"{scans}/assignment", "assignment.pdf", PDF),
    )

    assert sorted(response.status_code for response in responses) == [200, 413]
    assert len((await live_client.get(scans)).json()["items"]) == 1


async def test_download_opens_blob_before_parallel_replacement_removes_it(
    live_app: FastAPI, live_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = {"title": "ВКР", "template_slug": "test-vkr", "fields": TEST_TEMPLATES["test-vkr"]}
    created = await live_client.post(PROJECTS, json=body)
    assert created.status_code == 201
    url = f"{PROJECTS}/{created.json()['id']}/vkr/scans/title"
    assert (await put_scan(live_client, url, "title.pdf", PDF)).status_code == 200

    opening = asyncio.Event()
    can_open = asyncio.Event()
    replacement_staged = asyncio.Event()
    storage: Storage = live_app.state.storage
    open_stream = storage.open_stream
    put_held = blob_locks.put_held

    async def delayed_open(sha256: str) -> AsyncIterator[bytes]:
        opening.set()
        await can_open.wait()
        return await open_stream(sha256)

    async def stage_replacement(
        session: AsyncSession, storage: Storage, data: bytes | BinaryIO
    ) -> str:
        sha256 = await put_held(session, storage, data)
        replacement_staged.set()
        return sha256

    monkeypatch.setattr(storage, "open_stream", delayed_open)
    monkeypatch.setattr(blob_locks, "put_held", stage_replacement)
    download = asyncio.create_task(live_client.get(url))
    tasks = [download]
    try:
        await asyncio.wait_for(opening.wait(), 5)
        replacement = asyncio.create_task(put_scan(live_client, url, "новый.pdf", PDF + b"x"))
        tasks.append(replacement)
        await asyncio.wait_for(replacement_staged.wait(), 5)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(replacement), 0.25)
    finally:
        can_open.set()
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 5)

    downloaded, replaced = download.result(), replacement.result()
    assert downloaded.status_code == 200
    assert downloaded.content == PDF
    assert replaced.status_code == 200
    assert (await live_client.get(url)).content == PDF + b"x"


async def test_failed_storage_write_releases_orphan_and_keeps_old_scan(
    app: FastAPI, user_client: AsyncClient, vkr_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"{vkr_url}/vkr/scans/title"
    assert (await put_scan(user_client, url, "title.pdf", PDF)).status_code == 200
    real_put = blob_locks.put_held

    async def fail_after_storage(
        session: AsyncSession, storage: Storage, data: bytes | BinaryIO
    ) -> str:
        await real_put(session, storage, data)
        raise AppError(ErrorCode.INTERNAL, "Проверяем сбой записи скана", 500)

    monkeypatch.setattr(blob_locks, "put_held", fail_after_storage)
    result = await put_scan(user_client, url, "title.png", PNG)

    assert result.status_code == 500
    assert (await user_client.get(url)).content == PDF
    assert not await app.state.storage.exists(hashlib.sha256(PNG).hexdigest())


async def test_scan_access_requires_own_vkr_and_browser_session(
    user_client: AsyncClient,
    vkr_url: str,
    create_project: CreateProject,
    sign_up: SignUp,
    sign_in: SignIn,
) -> None:
    scans = f"{vkr_url}/vkr/scans"
    url = f"{scans}/title"
    assert (await put_scan(user_client, url, "title.pdf", PDF)).status_code == 200
    lab = await create_project()
    assert (await user_client.get(f"{PROJECTS}/{lab['id']}/vkr/scans")).status_code == 404

    await sign_up("foreign-scan@example.com")
    assert (await user_client.get(scans)).status_code == 404
    assert (await user_client.get(url)).status_code == 404
    assert (await user_client.delete(url)).status_code == 404
    assert (await put_scan(user_client, url, "title.pdf", PDF)).status_code == 404

    await sign_in(STUDENT_EMAIL)
    use_token(user_client, (await issue_token(user_client))["token"])
    assert (await user_client.get(scans)).status_code == 403
    assert (await user_client.get(url)).status_code == 403
    assert (await user_client.delete(url)).status_code == 403
    assert (await put_scan(user_client, url, "title.pdf", PDF)).status_code == 403


async def test_account_delete_cascades_and_keeps_shared_scan_contents(
    app: FastAPI,
    user_client: AsyncClient,
    vkr_url: str,
    db_session: AsyncSession,
    create_project: CreateProject,
    sign_up: SignUp,
    sign_in: SignIn,
) -> None:
    pid = UUID(vkr_url.rsplit("/", 1)[1])
    storage: Storage = app.state.storage
    scans = f"{vkr_url}/vkr/scans"
    assert (await put_scan(user_client, f"{scans}/title", "title.pdf", PDF)).status_code == 200
    assert (
        await put_scan(user_client, f"{scans}/supervisor_review", "review.png", PNG)
    ).status_code == 200
    await sign_up("shared-scan@example.com")
    foreign = await create_project()
    shared = f"{PROJECTS}/{foreign['id']}"
    assert (
        await user_client.post(f"{shared}/upload", files={"files": ("shared.png", PNG)})
    ).status_code == 200
    await sign_in(STUDENT_EMAIL)

    response = await delete_account(user_client)

    assert response.status_code == 204, response.text
    assert await db_session.get(Project, pid) is None
    assert await db_session.get(VkrScan, (pid, "title")) is None
    assert await db_session.get(VkrScan, (pid, "supervisor_review")) is None
    assert not await storage.exists(hashlib.sha256(PDF).hexdigest())
    assert await storage.exists(hashlib.sha256(PNG).hexdigest())


async def test_project_delete_cleans_scan_storage(
    app: FastAPI, user_client: AsyncClient, vkr_url: str
) -> None:
    url = f"{vkr_url}/vkr/scans/review"
    assert (await put_scan(user_client, url, "review.pdf", PDF)).status_code == 200
    assert (await user_client.delete(vkr_url)).status_code == 204
    assert (await user_client.get(url)).status_code == 404
    assert not await app.state.storage.exists(hashlib.sha256(PDF).hexdigest())
