"""Приёмка связей ВКР на реальном Postgres с отдельным соединением на запрос."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import update

from app.modules.auth.service import set_teacher_role
from app.modules.builds.models import Build
from app.modules.vkr_supervision.models import Preview
from tests.fake_compiler import PDF
from tests.helpers import PASSWORD, TEST_TEMPLATES, signed_up_client
from tests.test_bearer_auth import issue_token
from tests.test_vkr_supervisor_profile import CABINET, PROFILE

PROJECTS = "/api/v1/projects"
LINKS = f"{CABINET}/links"
CARDS = f"{CABINET}/projects"


async def new_project(client: AsyncClient, title: str, template: str = "test-vkr") -> str:
    response = await client.post(
        PROJECTS,
        json={"title": title, "template_slug": template, "fields": TEST_TEMPLATES[template]},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def make_teacher(app: FastAPI, client: AsyncClient, name: str) -> str:
    me = (await client.get("/api/v1/auth/me")).json()
    async with app.state.db_sessionmaker() as session:
        assert await set_teacher_role(session, UUID(me["user"]["id"]))
    profile = await client.put(f"{CABINET}/profile", json={**PROFILE, "full_name": name})
    assert profile.status_code == 200, profile.text
    response = await client.post(f"{CABINET}/code/rotate")
    assert response.status_code == 200, response.text
    return response.json()["code"]


@pytest.fixture
async def supervisor_clients(
    live_app: FastAPI,
) -> AsyncIterator[tuple[AsyncClient, AsyncClient, str]]:
    live_app.state.settings.app_encryption_key = SecretStr(Fernet.generate_key().decode())
    async with (
        signed_up_client(live_app, "student-vkr") as owner,
        signed_up_client(live_app, "teacher-vkr") as supervisor,
    ):
        code = await make_teacher(live_app, supervisor, PROFILE["full_name"])
        yield owner, supervisor, code


async def preview(client: AsyncClient, url: str, code: str) -> dict[str, str]:
    response = await client.post(f"{url}/preview", json={"code": code})
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"profile", "preview_id", "expires_at"}
    return {"preview_id": response.json()["preview_id"]}


async def test_supervisor_sees_only_card_until_either_side_unlinks(
    live_app: FastAPI,
    supervisor_clients: tuple[AsyncClient, AsyncClient, str],
) -> None:
    owner, supervisor, code = supervisor_clients
    student = {
        "last_name": "Петров",
        "first_name": "Пётр",
        "middle_name": "",
        "group_name": "ТЕСТ-01",
        "faculty": "",
        "department": "",
    }
    assert (await owner.put("/api/v1/profile", json=student)).status_code == 200
    project_id = await new_project(owner, "Синтетическая ВКР")
    project = f"{PROJECTS}/{project_id}"
    url = f"{project}/vkr/supervisor"

    ticket = await preview(owner, url, code)
    assert (await owner.get(url)).json() is None
    assert (await supervisor.get(CARDS)).json() == {"items": [], "has_more": False}
    assert (await supervisor.post(f"{url}/preview", json={"code": code})).status_code == 404

    confirmed = await owner.put(url, json=ticket)
    assert confirmed.status_code == 200, confirmed.text
    active = confirmed.json()
    assert active["profile"] == PROFILE
    assert (await owner.put(url, json=ticket)).json() == active
    assert (await supervisor.get(CARDS)).json() == {
        "items": [
            {
                "link_id": active["link_id"],
                "project_id": project_id,
                "title": "Синтетическая ВКР",
                "student_full_name": "Петров Пётр",
                "student_group": "ТЕСТ-01",
                "status": "not_submitted",
                "latest_submitted_id": None,
                "latest_reviewed_id": None,
                "accepted_submission_id": None,
                "latest_submitted_at": None,
                "has_unreviewed_submission": False,
                "activity": {"submissions": 0, "comments": 0, "statuses": 0, "cursor": None},
            }
        ],
        "has_more": False,
    }
    for path in ("", "/files/thesis.tex", "/builds/latest", "/messages", "/vkr/proposals"):
        assert (await supervisor.get(f"{project}{path}")).status_code == 404, path

    async with live_app.state.db_sessionmaker() as session:
        build = Build(
            project_id=UUID(project_id),
            status="ok",
            engine="xelatex",
            pdf_sha256=await live_app.state.storage.put(PDF),
            pdf_name="thesis",
        )
        session.add(build)
        await session.commit()
        pdf_url = f"/api/v1/builds/{build.id}/pdf"
    assert (await owner.get(pdf_url)).status_code == 200
    assert (await supervisor.get(pdf_url)).status_code == 404

    rotated = await supervisor.post(f"{CABINET}/code/rotate")
    assert rotated.status_code == 200
    assert (await owner.post(f"{url}/preview", json={"code": code})).status_code == 404
    assert (await owner.get(url)).json() == active
    newer_ticket = await preview(owner, url, rotated.json()["code"])
    assert newer_ticket != ticket
    assert (await owner.put(url, json=ticket)).json() == active

    assert (await owner.delete(f"{url}/{active['link_id']}")).status_code == 204
    assert (await supervisor.get(CARDS)).json() == {"items": [], "has_more": False}
    assert (await owner.put(url, json=ticket)).status_code == 409
    assert (await owner.put(url, json=newer_ticket)).status_code == 404
    updated = (await owner.put(url, json=await preview(owner, url, rotated.json()["code"]))).json()
    assert updated["link_id"] != active["link_id"]
    assert (await owner.delete(f"{url}/{active['link_id']}")).status_code == 404
    assert (await supervisor.delete(f"{LINKS}/{updated['link_id']}")).status_code == 204
    assert (await owner.get(url)).json() is None
    assert (await supervisor.get(CARDS)).json()["items"] == []


async def test_confirmation_is_project_scoped_expires_and_is_browser_only(
    live_app: FastAPI, supervisor_clients: tuple[AsyncClient, AsyncClient, str]
) -> None:
    owner, supervisor, code = supervisor_clients
    url = f"{PROJECTS}/{await new_project(owner, 'Проверка подтверждения')}/vkr/supervisor"
    other = f"{PROJECTS}/{await new_project(owner, 'Другая ВКР')}/vkr/supervisor"
    lab = f"{PROJECTS}/{await new_project(owner, 'Лабораторная', 'test-lab')}/vkr/supervisor"
    assert (await owner.post(f"{lab}/preview", json={"code": code})).status_code == 422
    ticket = await preview(owner, url, code)
    assert (await owner.put(other, json=ticket)).status_code == 404
    owner_token = (await issue_token(owner))["token"]
    teacher_token = (await issue_token(supervisor))["token"]
    headers = {"Authorization": f"Bearer {owner_token}"}
    assert (await owner.put(url, json=ticket, headers=headers)).status_code == 403
    assert (
        await owner.put(url, json=ticket, headers={"X-CSRF-Protection": "0"})
    ).status_code == 403
    assert (
        await supervisor.get(CARDS, headers={"Authorization": f"Bearer {teacher_token}"})
    ).status_code == 403

    async with live_app.state.db_sessionmaker() as session:
        await session.execute(
            update(Preview)
            .where(Preview.id == UUID(ticket["preview_id"]))
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()
    assert (await owner.put(url, json=ticket)).status_code == 409

    current = await preview(owner, url, code)
    assert current != ticket
    assert (await supervisor.post(f"{CABINET}/code/rotate")).status_code == 200
    assert (await owner.put(url, json=current)).status_code == 409


async def test_only_one_concurrent_supervisor_confirmation_wins(
    live_app: FastAPI, supervisor_clients: tuple[AsyncClient, AsyncClient, str]
) -> None:
    owner, first_teacher, first_code = supervisor_clients
    async with signed_up_client(live_app, "second-teacher") as second_teacher:
        second_code = await make_teacher(live_app, second_teacher, "Второй руководитель")
        project_id = await new_project(owner, "Гонка подтверждений")
        url = f"{PROJECTS}/{project_id}/vkr/supervisor"
        first_ticket = await preview(owner, url, first_code)
        second_ticket = await preview(owner, url, second_code)

        first_result, second_result = await asyncio.gather(
            owner.put(url, json=first_ticket), owner.put(url, json=second_ticket)
        )
        assert sorted((first_result.status_code, second_result.status_code)) == [200, 409]
        winner, loser = (
            (first_teacher, second_teacher)
            if first_result.status_code == 200
            else (second_teacher, first_teacher)
        )
        link_id = (await owner.get(url)).json()["link_id"]
        assert (await winner.get(CARDS)).json()["items"][0]["link_id"] == link_id
        assert (await loser.get(CARDS)).json()["items"] == []
        assert (await loser.delete(f"{LINKS}/{link_id}")).status_code == 404


@pytest.mark.parametrize("deleted_party", ["student", "teacher"])
async def test_account_deletion_revokes_link(
    supervisor_clients: tuple[AsyncClient, AsyncClient, str], deleted_party: str
) -> None:
    owner, supervisor, code = supervisor_clients
    project = f"{PROJECTS}/{await new_project(owner, 'Проверка каскада')}"
    url = f"{project}/vkr/supervisor"
    ticket = await preview(owner, url, code)
    assert (await owner.put(url, json=ticket)).status_code == 200
    departing = owner if deleted_party == "student" else supervisor
    response = await departing.request("DELETE", "/api/v1/account", json={"password": PASSWORD})
    assert response.status_code == 204, response.text
    if deleted_party == "student":
        assert (await supervisor.get(CARDS)).json()["items"] == []
    else:
        assert (await owner.get(f"{project}/files/thesis.tex")).status_code == 200
        assert (await owner.get(url)).json() is None
        assert (await owner.put(url, json=ticket)).status_code == 404
        assert (await owner.post(f"{url}/preview", json={"code": code})).status_code == 404
