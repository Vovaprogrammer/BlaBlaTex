"""Хранение профилей и кодов руководителей ВКР."""

from uuid import UUID

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.modules.vkr_supervision.schemas import PROFILE_TEXT_MAX_LENGTH


class Supervisor(Base):
    __tablename__ = "vkr_supervisors"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    full_name: Mapped[str] = mapped_column(String(PROFILE_TEXT_MAX_LENGTH))
    position: Mapped[str] = mapped_column(String(PROFILE_TEXT_MAX_LENGTH))
    degree: Mapped[str | None] = mapped_column(String(PROFILE_TEXT_MAX_LENGTH))
    department: Mapped[str] = mapped_column(String(PROFILE_TEXT_MAX_LENGTH))
    code_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    encrypted_code: Mapped[str | None] = mapped_column(String(255))
