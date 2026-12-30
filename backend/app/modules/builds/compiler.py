"""Клиент сервиса компиляции (architecture.md 9.7): tar.gz проекта туда, результат сборки обратно.

Компилятор ничего не знает о проектах и базе — только об архиве, главном файле и движке.
Ещё он отвечает на запросы SyncTeX по файлу сборки: место в PDF ↔ строка файла проекта.
"""

import asyncio
import gzip
import io
import tarfile
import zlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

import httpx
from pydantic import BaseModel, Field, ValidationError

from app.modules.builds.schemas import SyncTexEditOut, SyncTexViewOut
from app.modules.projects.schemas import Engine

CompileStatus = Literal["ok", "error", "timeout"]
DiffStage = Literal["latexdiff", "xelatex"]

# Сборка — до 60 с (9.8).
BUILD_TIMEOUT_S = 60
# Компилятор собирает не больше двух проектов сразу, остальные запросы ждут очереди (9.7).
QUEUE_WAIT_S = 120
# Сколько сборок один клиент (один процесс воркера) отправляет сразу; остальные ждут
# свободного места у себя, а не в очереди компилятора, где их ожидание ограничено.
MAX_PARALLEL_COMPILES = 2
SLOT_HEARTBEAT_S = 30
# Передача архива, распаковка и упаковка результата.
TRANSFER_MARGIN_S = 30
# /health и подключение отвечают сразу — долго ждать нечего.
CONNECT_TIMEOUT_S = 10
# Запрос SyncTeX: synctex отвечает до 10 с, и у таких запросов в компиляторе своя очередь,
# не больше двух сразу (9.7). Дольше ждать незачем — студент уже кликнул в другое место.
SYNCTEX_TIMEOUT = httpx.Timeout(
    connect=CONNECT_TIMEOUT_S, read=30, write=30, pool=CONNECT_TIMEOUT_S
)

_RESULT_FILES = ("output.pdf", "output.log", "output.synctex.gz")


class CompilerError(Exception):
    """Компилятор ответил не по контракту 9.7."""


class CompilerUnavailableError(CompilerError):
    """Компилятор не ответил: не запущен, перегружен или упал (5xx)."""


class CompilerRejectedError(CompilerError):
    """Компилятор отклонил запрос (422 или 413).

    Бэкенд заранее проверяет то же самое, поэтому такой ответ — ошибка в бэкенде, а не
    у пользователя. code и loc — из ответа 9.2, без текста: в нём бывают пути из проекта.
    """

    def __init__(self, status: int, code: str, locs: list[list[str | int]]) -> None:
        super().__init__(f"Компилятор отклонил запрос: {status} {code}")
        self.status = status
        self.code = code
        self.locs = locs


@dataclass(frozen=True)
class CompileResult:
    """Ответ компилятора: итог из result.json и файлы, которые он вернул."""

    status: CompileStatus
    # При таймауте — None.
    exit_code: int | None
    duration_ms: int
    pdf: bytes | None
    log: bytes
    synctex: bytes | None
    stage: DiffStage | None = None


class _ResultJson(BaseModel):
    status: CompileStatus
    exit_code: int | None
    duration_ms: int
    stage: DiffStage | None = None


class _Health(BaseModel):
    version: str


# Ответ 9.2 компилятора: из него нужны только код и места ошибок по полям.
class _RejectedField(BaseModel):
    loc: list[str | int]


class _RejectedDetails(BaseModel):
    errors: list[_RejectedField] = []


class _RejectedError(BaseModel):
    code: str
    details: _RejectedDetails = Field(default_factory=_RejectedDetails)


class _Rejected(BaseModel):
    error: _RejectedError


def compile_timeout(timeout_s: int) -> httpx.Timeout:
    """Таймауты запроса на сборку: сама сборка, очередь и передача.

    Не только чтение, но и запись: пока запрос ждёт очереди, компилятор не читает его тело,
    и большой архив не уходит целиком.
    """
    wait = timeout_s + QUEUE_WAIT_S + TRANSFER_MARGIN_S
    return httpx.Timeout(connect=CONNECT_TIMEOUT_S, read=wait, write=wait, pool=CONNECT_TIMEOUT_S)


def create_http_client(base_url: str) -> httpx.AsyncClient:
    """HTTP-клиент к компилятору. Один на приложение: соединения переиспользуются."""
    return httpx.AsyncClient(base_url=base_url, timeout=CONNECT_TIMEOUT_S)


class CompilerClient:
    """Запросы к компилятору. Любой сбой связи или ответ не по контракту — CompilerError."""

    def __init__(self, http: httpx.AsyncClient) -> None:
        self.http = http
        self._compile_slots = asyncio.Semaphore(MAX_PARALLEL_COMPILES)
        self.diff_preparation = asyncio.Semaphore(MAX_PARALLEL_COMPILES)

    async def version(self) -> str:
        """Версия сборочного окружения из GET /health — часть ключа кэша сборок."""
        response = await self._send(self.http.build_request("GET", "/health"))
        if response.status_code != 200:
            raise CompilerUnavailableError(f"/health ответил {response.status_code}")
        try:
            return _Health.model_validate_json(response.content).version
        except ValidationError as error:
            raise CompilerError("/health ответил без version") from error

    async def compile(
        self,
        archive: bytes,
        *,
        main: str,
        engine: Engine,
        timeout_s: int = BUILD_TIMEOUT_S,
        on_start: Callable[[], Awaitable[None]] | None = None,
    ) -> CompileResult:
        """Собирает проект из tar.gz. Ошибка LaTeX и таймаут — это результат, а не исключение.

        Больше MAX_PARALLEL_COMPILES сборок сразу клиент не отправляет: следующая ждёт.
        on_start продлевает срок сборки во время ожидания и перед отправкой запроса.
        """
        request = self.http.build_request(
            "POST",
            "/compile",
            files={"archive": ("project.tar.gz", archive, "application/gzip")},
            data={"main": main, "engine": engine, "timeout_s": str(timeout_s)},
            timeout=compile_timeout(timeout_s),
        )
        return await self._compile(request, on_start=on_start)

    async def compile_diff(
        self,
        from_archive: bytes,
        to_archive: bytes,
        *,
        from_main: str,
        to_main: str,
        timeout_s: int = BUILD_TIMEOUT_S,
    ) -> CompileResult:
        request = self.http.build_request(
            "POST",
            "/compile/diff",
            files={
                "from_archive": ("from.tar.gz", from_archive, "application/gzip"),
                "to_archive": ("to.tar.gz", to_archive, "application/gzip"),
            },
            data={"from_main": from_main, "to_main": to_main, "timeout_s": str(timeout_s)},
            timeout=compile_timeout(timeout_s),
        )
        return await self._compile(request)

    async def _compile(
        self,
        request: httpx.Request,
        *,
        on_start: Callable[[], Awaitable[None]] | None = None,
    ) -> CompileResult:
        # Один запрос на место на всё ожидание: повторный acquire после каждого
        # таймаута возвращал бы сборку в конец очереди.
        slot = asyncio.create_task(self._compile_slots.acquire())
        try:
            if on_start is not None:
                while not slot.done():
                    done, _ = await asyncio.wait({slot}, timeout=SLOT_HEARTBEAT_S)
                    if not done:
                        await on_start()
            await slot
            if on_start is not None:
                await on_start()
            response = await self._send(request)
        finally:
            if slot.cancel():
                await asyncio.gather(slot, return_exceptions=True)
            elif not slot.cancelled() and slot.result():
                self._compile_slots.release()
        if response.status_code in (413, 422):
            raise _rejected(response)
        if response.status_code != 200:
            raise CompilerUnavailableError(f"{request.url.path} ответил {response.status_code}")
        # Распаковка ответа — работа процессора, вместе с PDF это десятки МБ.
        return await asyncio.to_thread(parse_result, response.content)

    async def synctex_edit(
        self, synctex: bytes, *, page: int, x: float, y: float
    ) -> SyncTexEditOut:
        """Что написано в месте страницы PDF. Компилятор отвечает тем же видом, что API (9.1)."""
        fields = {"page": str(page), "x": str(x), "y": str(y)}
        return await self._synctex("edit", synctex, fields, SyncTexEditOut)

    async def synctex_view(self, synctex: bytes, *, path: str, line: int) -> SyncTexViewOut:
        """Где в PDF строка файла. Компилятор отвечает тем же видом, что API (9.1)."""
        return await self._synctex(
            "view", synctex, {"path": path, "line": str(line)}, SyncTexViewOut
        )

    async def _synctex[Answer: BaseModel](
        self, kind: str, synctex: bytes, fields: dict[str, str], answer: type[Answer]
    ) -> Answer:
        request = self.http.build_request(
            "POST",
            f"/synctex/{kind}",
            files={"synctex": ("output.synctex.gz", synctex, "application/gzip")},
            data=fields,
            timeout=SYNCTEX_TIMEOUT,
        )
        # Мимо _compile_slots: у SyncTeX в компиляторе своя очередь, сборки она не ждёт.
        response = await self._send(request)
        if response.status_code in (413, 422):
            raise _rejected(response)
        if response.status_code >= 500:
            # Компилятор работает, но synctex упал или не уложился в своё время — повтор
            # через минуту не поможет, это не «сервис недоступен».
            raise CompilerError(f"/synctex/{kind} ответил {response.status_code}")
        if response.status_code != 200:
            # Например, 404: компилятор старой версии, без SyncTeX.
            raise CompilerUnavailableError(f"/synctex/{kind} ответил {response.status_code}")
        try:
            return answer.model_validate_json(response.content)
        except ValidationError as error:
            raise CompilerError(f"/synctex/{kind} ответил не по контракту") from error

    async def _send(self, request: httpx.Request) -> httpx.Response:
        try:
            return await self.http.send(request)
        except httpx.RequestError as error:
            # Не запущен, обрыв связи, истёк таймаут или ответ не раскодировать.
            raise CompilerUnavailableError(type(error).__name__) from error


def _rejected(response: httpx.Response) -> CompilerRejectedError:
    try:
        error = _Rejected.model_validate_json(response.content).error
    except ValidationError:
        return CompilerRejectedError(response.status_code, "unknown", [])
    locs = [field.loc for field in error.details.errors]
    return CompilerRejectedError(response.status_code, error.code, locs)


def parse_result(data: bytes) -> CompileResult:
    """Разбирает tar.gz ответа: result.json и файлы сборки. Лишние файлы не читаются."""
    try:
        # gzip распаковывается целиком: так обрезанный ответ не сойдёт за целый —
        # tarfile сам по себе не замечает потерю хвоста архива.
        raw = gzip.decompress(data)
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
            files: dict[str, bytes] = {}
            for member in tar:
                if member.isfile() and member.name in ("result.json", *_RESULT_FILES):
                    content = tar.extractfile(member)
                    if content is not None:
                        files[member.name] = content.read()
        result = _ResultJson.model_validate_json(files["result.json"])
    # OSError — в том числе gzip.BadGzipFile.
    except (tarfile.TarError, EOFError, OSError, zlib.error, KeyError, ValidationError) as error:
        raise CompilerError("Ответ компилятора не разобрать") from error
    return CompileResult(
        status=result.status,
        exit_code=result.exit_code,
        duration_ms=result.duration_ms,
        pdf=files.get("output.pdf"),
        log=files.get("output.log", b""),
        synctex=files.get("output.synctex.gz"),
        stage=result.stage,
    )
