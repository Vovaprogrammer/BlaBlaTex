"""Профиль, код и назначение преподавателя через сервис авторизации."""

from uuid import UUID, uuid4

import pytest
from cryptography.fernet import Fernet
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.modules.auth.service import set_teacher_role
from app.modules.vkr_supervision.models import Supervisor
from app.modules.vkr_supervision.service import code_hash, rotate_stored_codes

CABINET = "/api/v1/supervision"
PROFILE = {
    "full_name": "Иванов Иван Иванович",
    "position": "Доцент",
    "degree": None,
    "department": "Кафедра информатики",
}


@pytest.fixture
def encryption_key(settings: Settings) -> bytes:
    key = Fernet.generate_key()
    settings.app_encryption_key = SecretStr(key.decode())
    return key


@pytest.fixture
async def teacher_id(user_client: AsyncClient, db_session: AsyncSession) -> UUID:
    me = (await user_client.get("/api/v1/auth/me")).json()
    user_id = UUID(me["user"]["id"])
    assert await set_teacher_role(db_session, user_id)
    return user_id


async def test_student_cannot_administer_supervisor_profile(
    user_client: AsyncClient, db_session: AsyncSession
) -> None:
    assert not await set_teacher_role(db_session, uuid4())
    assert (await user_client.get(f"{CABINET}/profile")).status_code == 403
    assert (await user_client.put(f"{CABINET}/profile", json=PROFILE)).status_code == 403
    assert (await user_client.post(f"{CABINET}/code/rotate")).status_code == 403
    assert (await user_client.get("/api/v1/auth/me")).json()["user"]["role"] == "student"


async def test_teacher_code_lifecycle(
    user_client: AsyncClient, db_session: AsyncSession, teacher_id: UUID, encryption_key: bytes
) -> None:
    assert await set_teacher_role(db_session, teacher_id)
    assert (await user_client.get(f"{CABINET}/profile")).json() == {"profile": None, "code": None}
    assert (await user_client.post(f"{CABINET}/code/rotate")).status_code == 404

    saved = await user_client.put(f"{CABINET}/profile", json=PROFILE)
    assert saved.status_code == 200 and saved.json() == PROFILE

    first = await user_client.post(f"{CABINET}/code/rotate")
    second = await user_client.post(f"{CABINET}/code/rotate")
    assert first.status_code == second.status_code == 200
    assert first.headers["cache-control"] == "private, no-store"
    code = second.json()["code"]
    assert code != first.json()["code"]

    cabinet = await user_client.get(f"{CABINET}/profile")
    assert cabinet.json() == {"profile": PROFILE, "code": code}
    assert cabinet.headers["cache-control"] == "private, no-store"
    row = await db_session.get_one(Supervisor, teacher_id)
    assert row.code_hash == code_hash(code)
    assert row.encrypted_code is not None and row.encrypted_code != code
    assert Fernet(encryption_key).decrypt(row.encrypted_code.encode()).decode() == code


async def test_reencrypt_code_keeps_its_value(
    user_client: AsyncClient,
    db_session: AsyncSession,
    teacher_id: UUID,
    encryption_key: bytes,
    settings: Settings,
) -> None:
    assert (await user_client.put(f"{CABINET}/profile", json=PROFILE)).status_code == 200
    response = await user_client.post(f"{CABINET}/code/rotate")
    assert response.status_code == 200
    code = response.json()["code"]
    new_key = Fernet.generate_key().decode()
    settings.app_encryption_key = SecretStr(f"{new_key},{encryption_key.decode()}")
    assert await rotate_stored_codes(db_session, settings) == (1, 0)
    settings.app_encryption_key = SecretStr(new_key)
    assert (await user_client.get(f"{CABINET}/profile")).json()["code"] == code
