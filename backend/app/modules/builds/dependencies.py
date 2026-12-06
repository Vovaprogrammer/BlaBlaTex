"""HTTP-часть сборок: как разбудить воркер и сборка из адреса."""

from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import DbSession
from app.core.errors import AppError, ErrorCode
from app.core.events import BuildDocument
from app.core.ratelimit import Limit, get_rate_limiter
from app.modules.auth.dependencies import BROWSER_ONLY_MESSAGE, CurrentPrincipal, Principal
from app.modules.auth.models import User
from app.modules.builds import service
from app.modules.builds.compiler import CompilerClient
from app.modules.builds.models import Build
from app.modules.builds.tasks import Enqueue, enqueue_build

BUILD_NOT_FOUND_MESSAGE = "Сборка не найдена"
# Запросов SyncTeX на студента — edit и view вместе, с сайта и по токену (9.1). Сайт спрашивает
# позицию курсора, когда он остановился, и не повторяет её для той же строки: это 10–30
# запросов в минуту. Каждый запрос запускает synctex в компиляторе.
SYNCTEX_LIMIT = Limit(count=120, period_s=60)


def get_enqueue() -> Enqueue:
    """Как отправить сборку воркеру: задача в очереди Redis. В тестах — подмена get_enqueue."""
    return enqueue_build


def require_document_access(document: BuildDocument, principal: Principal) -> None:
    """PDF со сканами использует те же правила доступа, что и сами сканы."""
    if document == "electronic" and principal.via != "session":
        raise AppError(ErrorCode.FORBIDDEN, BROWSER_ONLY_MESSAGE, 403)


async def get_owned_build(bid: UUID, principal: CurrentPrincipal, session: DbSession) -> Build:
    """Сборка {bid} из проекта текущего пользователя. Нет такой или она чужая — 404."""
    build = await service.get_owned_build(session, bid, principal.user.id)
    if build is None:
        raise AppError(ErrorCode.NOT_FOUND, BUILD_NOT_FOUND_MESSAGE, 404)
    require_document_access(build.document, principal)
    return build


def get_api_compiler(request: Request) -> CompilerClient | None:
    """Клиент компилятора в API: по версии из /health проверки находят сборку текущих
    файлов, а запросы SyncTeX идут через него в компилятор (9.1). Его создаёт lifespan;
    без lifespan (тесты) — None: проверки просто ставят сборку, а SyncTeX отвечает 500,
    как при недоступном компиляторе."""
    compiler: CompilerClient | None = getattr(request.app.state, "compiler", None)
    return compiler


async def start_synctex_request(request: Request, user: User, session: AsyncSession) -> None:
    """Лимит запросов SyncTeX, и соединение с базой — обратно в пул.

    Дальше база не нужна, а ответ компилятора бывает и через секунды: он запускает synctex,
    и у таких запросов своя очередь. Держи каждый запрос соединение всё это время, частые
    запросы позиции курсора заняли бы весь пул.
    """
    await get_rate_limiter(request).check("synctex", str(user.id), SYNCTEX_LIMIT)
    await session.close()


BuildEnqueue = Annotated[Enqueue, Depends(get_enqueue)]
OwnedBuild = Annotated[Build, Depends(get_owned_build)]
ApiCompiler = Annotated[CompilerClient | None, Depends(get_api_compiler)]
