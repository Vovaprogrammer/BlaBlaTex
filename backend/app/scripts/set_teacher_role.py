"""Назначает роль преподавателя проверенному оператором аккаунту по UUID."""

import argparse
import asyncio
from uuid import UUID

import structlog

from app.core.config import get_settings
from app.core.db import create_engine, create_sessionmaker
from app.modules.auth.service import set_teacher_role

logger = structlog.get_logger(__name__)


async def assign(user_id: UUID) -> bool:
    engine = create_engine(get_settings())
    try:
        async with create_sessionmaker(engine)() as session:
            return await set_teacher_role(session, user_id)
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Назначить роль преподавателя")
    parser.add_argument("user_id", type=UUID, help="UUID существующего аккаунта")
    args = parser.parse_args()
    if not asyncio.run(assign(args.user_id)):
        logger.error(
            "teacher_role_not_assigned", reason="Аккаунт студента или преподавателя не найден"
        )
        return 1
    logger.info("teacher_role_assigned", user_id=str(args.user_id))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
