"""Кабинет руководителя: профиль, код и его шифрование."""

import hashlib
import secrets

from cryptography.fernet import InvalidToken, MultiFernet
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.encryption import application_cipher
from app.core.errors import AppError, ErrorCode
from app.modules.auth import service as auth
from app.modules.auth.models import User
from app.modules.vkr_supervision.models import Supervisor
from app.modules.vkr_supervision.schemas import SupervisorProfile, SupervisorSettings


def require_teacher(user: User) -> None:
    if user.role != "teacher":
        raise AppError(ErrorCode.FORBIDDEN, "Кабинет доступен преподавателям", 403)


def code_hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def public_profile(row: Supervisor) -> SupervisorProfile:
    return SupervisorProfile.model_validate(row, from_attributes=True)


def _require_cipher(settings: Settings) -> MultiFernet:
    cipher = application_cipher(settings)
    if cipher is None:
        raise AppError(ErrorCode.INTERNAL, "Код руководителя пока недоступен", 503)
    return cipher


async def get_settings(session: AsyncSession, user: User, settings: Settings) -> SupervisorSettings:
    require_teacher(user)
    row = await session.get(Supervisor, user.id)
    if row is None:
        return SupervisorSettings(profile=None, code=None)
    code = None
    if row.encrypted_code is not None:
        try:
            code = _require_cipher(settings).decrypt(row.encrypted_code.encode()).decode()
        except InvalidToken:
            raise AppError(
                ErrorCode.INTERNAL, "Не удалось прочитать код руководителя. Выпустите новый", 503
            ) from None
    return SupervisorSettings(profile=public_profile(row), code=code)


async def save_profile(
    session: AsyncSession, user: User, profile: SupervisorProfile
) -> SupervisorProfile:
    require_teacher(user)
    if not await auth.lock_user_reference(session, user.id):
        raise AppError(ErrorCode.UNAUTHORIZED, "Войдите снова", 401)
    values = profile.model_dump()
    await session.execute(
        insert(Supervisor)
        .values(user_id=user.id, **values)
        .on_conflict_do_update(index_elements=[Supervisor.user_id], set_=values)
    )
    await session.commit()
    return profile


async def rotate_code(session: AsyncSession, user: User, settings: Settings) -> str:
    require_teacher(user)
    row = await session.get(Supervisor, user.id, with_for_update=True, populate_existing=True)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, "Сначала заполните профиль руководителя", 404)
    cipher = _require_cipher(settings)
    code = secrets.token_urlsafe(16)
    row.code_hash = code_hash(code)
    row.encrypted_code = cipher.encrypt(code.encode()).decode()
    await session.commit()
    return code


async def rotate_stored_codes(session: AsyncSession, settings: Settings) -> tuple[int, int]:
    """Перешифровывает действующие коды, их хеши и связи сохраняются."""
    cipher = _require_cipher(settings)
    rows = await session.scalars(
        select(Supervisor).where(Supervisor.encrypted_code.is_not(None)).with_for_update()
    )
    rotated = broken = 0
    for row in rows:
        if row.encrypted_code is None:
            continue
        try:
            row.encrypted_code = cipher.rotate(row.encrypted_code.encode()).decode()
        except InvalidToken:
            broken += 1
        else:
            rotated += 1
    await session.commit()
    return rotated, broken
