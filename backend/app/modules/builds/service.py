"""Сборки: файлы проекта → архив → компилятор → артефакты в Storage и строка в builds.

Сборка проходит статусы queued → running → ok | error | timeout. queue_build ставит её
в очередь, воркер собирает (run_project_builds, задача — builds/tasks.py). У проекта не
больше одной сборки каждого вида в очереди и одной идущей — это держат уникальные индексы
(models.py), так что сборки одного проекта не идут параллельно, сколько бы ни было
воркеров. Файлы проекта модуль читает только через сервис projects.

Вкладки узнают о сборке из событий (9.3): build.started — когда сборка началась
(running), а не когда её поставили в очередь, build.finished — когда записан итог.
Оба шлёт тот, кто ведёт сборку, одно за другим, поэтому «началась» всегда приходит
раньше «готова». Сборку в очереди вкладка, нажавшая «Собрать», видит в ответе POST.
"""

import asyncio
import hashlib
import io
import json
import re
import tarfile
import time
import uuid
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, replace
from datetime import timedelta

import structlog
from sqlalchemy import (
    ColumnElement,
    Select,
    and_,
    delete,
    exists,
    func,
    select,
    text,
    union,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from app.core import blob_locks
from app.core.errors import INTERNAL_MESSAGE, AppError, ErrorCode
from app.core.events import (
    BuildDocument,
    BuildFinishedData,
    BuildStartedData,
    EventPublisher,
    EventType,
)
from app.core.storage import BlobNotFoundError, Storage
from app.modules.builds import vkr
from app.modules.builds.compiler import (
    BUILD_TIMEOUT_S,
    CompilerClient,
    CompilerError,
    CompileResult,
    CompilerRejectedError,
    CompilerUnavailableError,
)
from app.modules.builds.log_parser import parse_log
from app.modules.builds.models import ONE_QUEUED_WHERE, ONE_RUNNING_INDEX, Build
from app.modules.builds.schemas import (
    BuildError,
    BuildStatus,
    SyncTexBox,
    SyncTexEditOut,
    SyncTexViewOut,
)
from app.modules.projects import service as projects_service
from app.modules.projects.models import File, Project
from app.modules.projects.paths import OUT_DIR, is_in_out_dir
from app.modules.projects.schemas import Engine
from app.modules.templates import service as templates_service
from app.modules.vkr_outline.index import is_outline_source, outline_revision

logger = structlog.get_logger(__name__)

MB = 1024 * 1024
# PDF — до 50 МБ (9.8).
MAX_PDF_BYTES = 50 * MB
# Лимиты компилятора на архив (9.7): больше он не примет.
MAX_INPUT_BYTES = 200 * MB
MAX_INPUT_FILES = 10_000
# Правило компилятора для имени главного файла (9.7): latexmk передаёт его через shell.
_MAIN_NAME = re.compile(r"[\w\-. /]+\.tex")

FINISHED_STATUSES: frozenset[BuildStatus] = frozenset(("ok", "error", "timeout"))
# Сборка идёт дольше — значит, её воркер упал. Считается от started_at: от начала сборки,
# а когда воркер получил место у компилятора — от отправки ему. Ожидание в очереди и места
# у компилятора не в счёт: под нагрузкой оно законно. Живой воркер укладывается в сборку
# (60 с), передачу файлов (до 30 с) и очередь компилятора: при одном процессе воркера её
# нет, при двух — до минуты.
STALE_AFTER = timedelta(minutes=3)
STALE_MESSAGE = "Сборка зависла и остановлена. Запустите её ещё раз."
# Сборка ждёт дольше, хотя у проекта ничего не идёт, — значит, её задание потерялось:
# например, упал воркер, который вёл предыдущую сборку проекта и передал бы очередь ей.
LOST_AFTER = timedelta(minutes=1)
# Как часто wait_for_build смотрит статус сборки.
WAIT_POLL_S = 1.0

COMPILER_UNAVAILABLE_MESSAGE = "Сервис сборки сейчас недоступен. Попробуйте через минуту."
SYNCTEX_MISSING_MESSAGE = (
    "Для этой сборки переход между PDF и текстом недоступен. Соберите проект ещё раз."
)
SYNCTEX_UNAVAILABLE_MESSAGE = (
    "Не получилось найти место: сервис сборки сейчас недоступен. Попробуйте через минуту."
)
SYNCTEX_TOO_LARGE_MESSAGE = "Отчёт слишком большой для перехода между PDF и текстом."
# Внешний ключ builds → projects (имя по соглашению из core/db.py).
_PROJECT_FK = "fk_builds_project_id_projects"


# Поля итога: их записывает в строку сборки _finish.
@dataclass(frozen=True)
class _Artifacts:
    """Файлы сборки, которых ещё нет в Storage. Их кладёт _finish в транзакции, которая
    запишет на них ссылку, — под замком (core/blob_locks.py): уборка хранилища их не удалит."""

    pdf: bytes | None = None
    log: bytes | None = None
    synctex: bytes | None = None


_RESULT_FIELDS = (
    "status",
    "engine",
    "inputs_hash",
    "vkr_source_revision",
    "vkr_inputs_digest",
    "pdf_sha256",
    "log_sha256",
    "synctex_sha256",
    "errors",
    "pages",
    "duration_ms",
    "pdf_name",
)


@dataclass(frozen=True)
class BuildInput:
    """Файл, который уходит в сборку. Текст уже в памяти, бинарный читается из Storage."""

    path: str
    sha256: str
    text: bytes | None


async def queue_build(
    session: AsyncSession, project: Project, document: BuildDocument = "main"
) -> tuple[Build, bool]:
    """Ставит сборку проекта в очередь и возвращает её и признак «новая». Коммитит сессию.

    Если сборка этого документа уже ждёт в очереди, новая не создаётся — возвращается та: файлы
    она прочитает, когда начнётся, поэтому соберёт и последние правки. Идущая сборка не
    мешает: новая начнётся после неё. Проект удалили — 404.
    """
    _check_clean(session, "queue_build")
    # Ожидающую сборку могут начать между вставкой и чтением — тогда ставим новую.
    for _ in range(3):
        try:
            build = await session.scalar(
                insert(Build)
                .values(
                    project_id=project.id,
                    document=document,
                    status="queued",
                    engine=vkr.engine_for_document(project, document),
                    errors=[],
                )
                # Условие индекса — текстом. Параметром Postgres после пяти выполнений на
                # соединении перейдёт на общий план, не найдёт индекс, и сборки упадут с 500.
                .on_conflict_do_nothing(
                    index_elements=[Build.project_id, Build.document],
                    index_where=text(ONE_QUEUED_WHERE),
                )
                .returning(Build)
            )
        except IntegrityError as error:
            await _raise_if_project_gone(session, error)
            raise
        created = build is not None
        if build is None:
            build = await session.scalar(_queued_build(project.id, document))
        if build is not None:
            await session.commit()
            return build, created
    raise RuntimeError("Не удалось поставить сборку в очередь: её всё время начинают")


async def start_build(
    session: AsyncSession, events: EventPublisher, build_id: uuid.UUID
) -> Build | None:
    """Начинает сборку из очереди: queued → running. Коммитит сессию и шлёт build.started.

    None — сборку уже начали (задание пришло повторно) или у проекта идёт другая сборка:
    эту возьмёт тот, кто ведёт ту (run_project_builds).
    """
    _check_clean(session, "start_build")
    build: Build | None = None
    try:
        # Точка сохранения: при отказе откатывается только она, а не вся транзакция —
        # полный откат сбросил бы объекты сессии, и в async их уже не прочитать.
        async with session.begin_nested():
            build = await session.scalar(
                update(Build)
                .where(Build.id == build_id, Build.status == "queued")
                .values(status="running", started_at=func.now())
                .returning(Build)
            )
    except IntegrityError as error:
        if ONE_RUNNING_INDEX not in str(error.orig):
            raise
    await session.commit()
    if build is not None:
        data = BuildStartedData(build_id=build.id, document=build.document)
        await events.publish(build.project_id, EventType.BUILD_STARTED, data)
    return build


async def resolve_enqueue_failure(session: AsyncSession, build_id: uuid.UUID) -> bool:
    """Удаляет ожидающую сборку. Возвращает True, только если воркер уже принял её."""
    removed = await session.scalar(
        delete(Build).where(Build.id == build_id, Build.status == "queued").returning(Build.id)
    )
    # При удалении проекта сборка тоже исчезает. Не подтверждаем несуществующий ID.
    status = None
    if removed is None:
        status = await session.scalar(select(Build.status).where(Build.id == build_id))
    await session.commit()
    return status is not None and status != "queued"


async def run_queued_build(
    session: AsyncSession,
    storage: Storage,
    compiler: CompilerClient,
    events: EventPublisher,
    build_id: uuid.UUID,
) -> Build | None:
    """Начинает сборку из очереди, собирает и записывает итог.

    Ошибки LaTeX, таймаут, проблемы проекта и недоступный компилятор — это итог сборки
    (status=error или timeout и сообщение в errors), а не исключение. None — сборку не
    начали (см. start_build) или её итог уже не нужен: сборку посчитали зависшей или
    удалили вместе с проектом. Сессия коммитится по ходу: на время сборки соединение
    возвращается в пул.
    """
    build = await start_build(session, events, build_id)
    if build is None:
        return None
    return await _run_started(session, storage, compiler, events, build)


async def run_project_builds(
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: Storage,
    compiler: CompilerClient,
    events: EventPublisher,
    build_id: uuid.UUID,
) -> None:
    """Собирает сборку из очереди, а за ней — ожидающие сборки того же проекта.

    Так сборки проекта идут по одной без блокировок: начать вторую не даст база
    (start_build вернёт None), а следующую из очереди берёт тот, кто закончил предыдущую.
    """
    next_id: uuid.UUID | None = build_id
    while next_id is not None:
        async with sessionmaker() as session:
            build = await start_build(session, events, next_id)
            if build is None:
                return
            project_id = build.project_id
            await _run_started(session, storage, compiler, events, build)
            next_id = await session.scalar(
                select(Build.id)
                .where(_is_queued(project_id))
                .order_by(Build.created_at, Build.id)
                .limit(1)
            )


_ARTIFACT_COLUMNS = (Build.pdf_sha256, Build.log_sha256, Build.synctex_sha256)


async def owner_blobs(session: AsyncSession, owner_id: uuid.UUID) -> set[str]:
    """sha256 PDF, логов и SyncTeX всех сборок в проектах владельца."""
    queries = [
        select(column)
        .join(Project, Project.id == Build.project_id)
        .where(Project.owner_id == owner_id, column.is_not(None))
        for column in _ARTIFACT_COLUMNS
    ]
    return {sha256 for sha256 in await session.scalars(union(*queries)) if sha256}


async def referenced_blobs(session: AsyncSession, sha256s: Collection[str]) -> set[str]:
    """Какие из sha256 — PDF, лог или SyncTeX какой-нибудь сборки."""
    if not sha256s:
        return set()
    wanted = list(sha256s)
    queries = [select(column).where(column.in_(wanted)) for column in _ARTIFACT_COLUMNS]
    return {sha256 for sha256 in await session.scalars(union(*queries)) if sha256}


async def mark_stale_builds(session: AsyncSession, events: EventPublisher) -> list[Build]:
    """Ставит timeout сборкам, которые идут дольше STALE_AFTER, и возвращает их.

    Их воркер, скорее всего, упал. Если он всё же жив, его итог уже не запишется
    (_finish пишет только в идущую сборку). Коммитит сессию; по каждой сборке вкладкам
    уходит build.finished.
    """
    stale = [_problem(STALE_MESSAGE).model_dump()]
    builds = list(
        await session.scalars(
            update(Build)
            .where(Build.status == "running", Build.started_at < func.now() - STALE_AFTER)
            .values(status="timeout", errors=stale)
            .returning(Build)
        )
    )
    await session.commit()
    for build in builds:
        logger.warning("build_stale", build_id=str(build.id), project_id=str(build.project_id))
        await _publish_finished(events, build)
    return builds


async def lost_queued_builds(session: AsyncSession) -> list[uuid.UUID]:
    """Резервирует сборки для повторной отправки. До обращения к брокеру нужен commit."""
    running = aliased(Build)
    last_attempt = func.coalesce(Build.last_retry_at, Build.created_at)
    result = await session.scalars(
        select(Build.id)
        .where(
            Build.status == "queued",
            last_attempt < func.now() - LOST_AFTER,
            ~exists().where(running.project_id == Build.project_id, running.status == "running"),
        )
        .order_by(last_attempt, Build.id)
        .limit(32)
        .with_for_update(skip_locked=True)
    )
    ids = list(result)
    if ids:
        # now() в PostgreSQL указывает на начало транзакции, до ожидания блокировок.
        await session.execute(
            update(Build).where(Build.id.in_(ids)).values(last_retry_at=func.clock_timestamp())
        )
    return ids


async def wait_for_build(
    sessionmaker: async_sessionmaker[AsyncSession],
    build_id: uuid.UUID,
    *,
    poll_s: float = WAIT_POLL_S,
    timeout_s: float | None = None,
) -> Build | None:
    """Ждёт итог сборки — для compile() у ИИ-агента (B2.5).

    Статус смотрится в базе раз в poll_s секунд: соединение между проверками свободно,
    а событий (B2.4) функция не ждёт. None — сборки больше нет: проект удалили.

    timeout_s — сколько ждать; не дождались — TimeoutError. Срок проверяется между
    проверками, а не посреди запроса к базе: asyncio.timeout снаружи мог бы оборвать
    запрос на середине, и соединение пришлось бы выбросить.
    """
    deadline = None if timeout_s is None else time.monotonic() + timeout_s
    while True:
        async with sessionmaker() as session:
            build = await session.get(Build, build_id)
        if build is None or build.status in FINISHED_STATUSES:
            return build
        if deadline is None:
            await asyncio.sleep(poll_s)
            continue
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError
        # Последняя проверка — ровно к сроку: сборка, закончившаяся в последний момент,
        # не потеряется.
        await asyncio.sleep(min(poll_s, left))


async def build_after_wait(
    sessionmaker: async_sessionmaker[AsyncSession],
    build_id: uuid.UUID,
    *,
    timeout_s: float,
    poll_s: float = WAIT_POLL_S,
) -> Build | None:
    """Сборка, как только она закончится, но не позже timeout_s: тогда — как есть сейчас.

    Для GET /builds/{bid}?wait (9.1): клиент получает итог одним запросом, а не опрашивает
    сборку каждую секунду. None — сборки больше нет: проект удалили.
    """
    try:
        return await wait_for_build(sessionmaker, build_id, poll_s=poll_s, timeout_s=timeout_s)
    except TimeoutError:
        async with sessionmaker() as session:
            return await session.get(Build, build_id)


async def get_owned_build(
    session: AsyncSession, build_id: uuid.UUID, owner_id: uuid.UUID
) -> Build | None:
    """Сборка проекта владельца или None: чужая и несуществующая сборка не различаются."""
    build = await session.get(Build, build_id)
    if build is None:
        return None
    project = await projects_service.get_owned_project(session, build.project_id, owner_id)
    return build if project is not None else None


async def legacy_pdf_name(session: AsyncSession, build: Build) -> str | None:
    """Имя PDF сборки до B3.2, у которой pdf_name нет: по данным проекта сейчас. None —
    проект только что удалили, а с ним и сборку."""
    project = await projects_service.get_project(session, build.project_id)
    if project is None:
        return None
    return await templates_service.project_report_name(session, project)


async def latest_build(
    session: AsyncSession,
    project_id: uuid.UUID,
    *,
    document: BuildDocument = "main",
    status: BuildStatus | None = None,
) -> Build | None:
    """Последняя поставленная сборка проекта, в том числе ещё не законченная, или None,
    если сборок ещё не было. С status — последняя сборка с этим статусом: например, ok —
    её PDF студент видит, даже если следующая сборка упала."""
    query = select(Build).where(Build.project_id == project_id, Build.document == document)
    if status is not None:
        query = query.where(Build.status == status)
    return await session.scalar(query.order_by(Build.created_at.desc(), Build.id).limit(1))


def find_input_problem(files: list[File], main: str) -> BuildError | None:
    """Проблема проекта, из-за которой компилятор его не примет (9.7), или None.

    Проверяется до вызова компилятора, чтобы показать понятную ошибку там же, где
    ошибки LaTeX, — её увидит и пользователь, и ИИ-агент.
    """
    if main.startswith("-") or not _MAIN_NAME.fullmatch(main):
        return _problem(
            f"В имени главного файла «{main}» есть недопустимые символы. "
            "Можно только буквы, цифры, пробел и _ - . /"
        )
    if not any(file.path == main and file.kind == "text" for file in files):
        return _problem(f"В проекте нет главного файла {main}. Создайте его или верните удалённый.")
    if any(is_in_out_dir(file.path) for file in files):
        return _problem(
            f"Папка {OUT_DIR}/ в корне проекта занята: туда сборка пишет результаты. "
            f"Переименуйте её, например в output/."
        )
    if len(files) > MAX_INPUT_FILES or sum(file.size for file in files) > MAX_INPUT_BYTES:
        return _problem(
            f"Проект слишком большой для сборки: больше {MAX_INPUT_BYTES // MB} МБ "
            f"или {MAX_INPUT_FILES} файлов."
        )
    return None


def inputs_hash(
    inputs: list[BuildInput],
    *,
    engine: Engine,
    main: str,
    version: str,
    document: BuildDocument = "main",
) -> str:
    """Ключ кэша (architecture.md 6): файлы (путь и sha256), движок, главный файл и версия
    компилятора. Порядок файлов не важен."""
    payload = {
        "files": sorted((item.path, item.sha256) for item in inputs),
        "engine": engine,
        "main": main,
        "compiler": version,
    }
    # У основного документа прежний ключ: старый PDF можно взять из кэша после миграции.
    if document != "main":
        payload["document"] = document
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()


def files_key(files: list[File], *, engine: Engine, main: str, version: str) -> str:
    """Ключ кэша для этих файлов сборки — тот же, что посчитает воркер (раздел 6)."""
    inputs = [build_input(file) for file in files]
    return inputs_hash(inputs, engine=engine, main=main, version=version)


def vkr_files_digest(
    files: list[File], *, engine: Engine, main: str, document: BuildDocument
) -> str:
    """Отпечаток входов документа для отправки, независимо от версии компилятора."""
    return inputs_hash(
        _build_inputs(files, []), engine=engine, main=main, version="", document=document
    )


async def finished_build(session: AsyncSession, project_id: uuid.UUID, key: str) -> Build | None:
    """Последняя законченная сборка проекта с ключом кэша key, с любым итогом: по её итогу
    и логу проверки читают PDF текущих файлов (9.1)."""
    return await session.scalar(
        select(Build)
        .where(
            Build.project_id == project_id,
            Build.document == "main",
            Build.inputs_hash == key,
            Build.status.in_(FINISHED_STATUSES),
        )
        .order_by(Build.created_at.desc(), Build.id)
        .limit(1)
    )


def pack_project(files: list[tuple[str, bytes]]) -> bytes:
    """tar.gz для компилятора: только обычные файлы, папки следуют из путей."""
    buffer = io.BytesIO()
    now = int(time.time())
    # Картинки уже сжаты, а текст и так маленький: сильнее сжимать — только тратить процессор.
    with tarfile.open(fileobj=buffer, mode="w:gz", compresslevel=1) as tar:
        for path, data in files:
            info = tarfile.TarInfo(path)
            info.size = len(data)
            info.mode = 0o644
            info.mtime = now
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _check_clean(session: AsyncSession, name: str) -> None:
    if session.new or session.dirty or session.deleted:
        raise RuntimeError(f"{name} коммитит сессию: сначала запишите или отмените изменения")


def _is_queued(project_id: uuid.UUID) -> ColumnElement[bool]:
    return and_(Build.project_id == project_id, Build.status == "queued")


def _queued_build(project_id: uuid.UUID, document: BuildDocument) -> Select[tuple[Build]]:
    return select(Build).where(_is_queued(project_id), Build.document == document)


class _BuildStopped(Exception):
    """Сборку уже завершили или удалили, отправлять архив больше не нужно."""


async def _run_started(
    session: AsyncSession,
    storage: Storage,
    compiler: CompilerClient,
    events: EventPublisher,
    build: Build,
) -> Build | None:
    """Собирает начатую сборку и записывает итог; None — итог уже не нужен."""
    # Значения — заранее: после отката ниже объекты сессии сброшены.
    build_id, project_id = build.id, build.project_id
    project = await projects_service.get_project(session, project_id)
    if project is None:
        # Проект удалили, а с ним и сборку.
        return None
    engine = vkr.engine_for_document(project, build.document)

    async def restart_clock() -> None:
        # Ожидание места у компилятора не в счёт зависания (STALE_AFTER).
        active = await session.scalar(
            update(Build)
            .where(Build.id == build_id, Build.status == "running")
            .values(started_at=func.now())
            .returning(Build.id)
        )
        await session.commit()
        if active is None:
            raise _BuildStopped

    artifacts = _Artifacts()
    try:
        result, cached, artifacts = await _produce(
            session, storage, compiler, project, build.document, on_compile=restart_clock
        )
    except _BuildStopped:
        return None
    except vkr.ElectronicBuildError as error:
        result, cached = _failure(engine, str(error)), False
    except CompilerError as error:
        result, cached = _failure(engine, _compiler_failure_message(project_id, error)), False
    except Exception:
        # Ошибка в коде или сбой базы: сборка не должна висеть «идущей» до проверки зависших.
        logger.exception("build_crashed", build_id=str(build_id), project_id=str(project_id))
        # Транзакция могла оборваться посреди запроса — без отката итог не записать.
        await session.rollback()
        result, cached = _failure(engine, INTERNAL_MESSAGE), False
    return await _finish(session, storage, events, build_id, result, artifacts, cached=cached)


async def _produce(
    session: AsyncSession,
    storage: Storage,
    compiler: CompilerClient,
    project: Project,
    document: BuildDocument,
    *,
    on_compile: Callable[[], Awaitable[None]] | None = None,
) -> tuple[Build, bool, _Artifacts]:
    """Собирает проект и возвращает итог — поля строки builds из _RESULT_FIELDS, — признак
    «из кэша» и новые файлы сборки, которые ещё не в Storage. Сбой компилятора —
    CompilerError: что с ним делать, решает вызывающий. on_compile вызывается во время
    ожидания места и перед отправкой запроса (см. CompilerClient.compile)."""
    files = vkr.build_files(
        await projects_service.list_build_files(session, project.id), project.kind, document
    )
    main = vkr.main_file(project, document)
    engine = vkr.engine_for_document(project, document)
    # Имя — по тем же данным, что meta.tex этой сборки: студент скачает «ЛР3_…», если
    # на титуле тройка, даже если потом поменял номер и не пересобрал (9.1).
    pdf_name = vkr.pdf_name(await templates_service.project_report_name(session, project), document)
    problem = find_input_problem(files, main)
    extra = []
    scan_markers = []
    if document == "electronic" and problem is None:
        extra, scan_markers = await vkr.electronic_files(session, storage, project, files)
        if len(files) + len(extra) > MAX_INPUT_FILES or (
            sum(file.size for file in files) + sum(len(data) for _, data in extra) > MAX_INPUT_BYTES
        ):
            raise vkr.ElectronicBuildError("Записка со сканами превышает лимит входов компилятора.")
    await _release_connection(session)

    if problem is not None:
        errors = [problem.model_dump()]
        build = Build(
            status="error",
            engine=engine,
            inputs_hash=await _problem_key(compiler, files, engine, main, document),
            errors=errors,
            pdf_name=pdf_name,
        )
        return build, False, _Artifacts()

    # sha256 всех текстов проекта — работа процессора, не для цикла событий.
    inputs = await asyncio.to_thread(_build_inputs, files, extra)
    version = await compiler.version()
    key = inputs_hash(inputs, engine=engine, main=main, version=version, document=document)

    digest = (
        inputs_hash(inputs, engine=engine, main=main, version="", document=document)
        if project.kind == "vkr" and document in ("main", "slides")
        else None
    )
    source_revision = None
    if project.kind == "vkr" and document in ("main", "electronic"):
        outline_paths = {
            file.path
            for file in files
            if file.role == "source"
            and file.content is not None
            and is_outline_source(file.path, main)
        }
        source_revision = outline_revision(
            main, {item.path: item.sha256 for item in inputs if item.path in outline_paths}
        )
    cached = await _find_cached(session, storage, project.id, document, key)
    if cached is not None:
        # Файлы в Storage не копируются — они лежат по sha256.
        build = Build(
            status="ok",
            engine=engine,
            inputs_hash=key,
            vkr_source_revision=source_revision,
            vkr_inputs_digest=digest,
            pdf_sha256=cached.pdf_sha256,
            log_sha256=cached.log_sha256,
            synctex_sha256=cached.synctex_sha256,
            errors=list(cached.errors),
            pages=cached.pages,
            duration_ms=cached.duration_ms,
            pdf_name=pdf_name,
        )
        return build, True, _Artifacts()
    await _release_connection(session)

    archive = await pack_input_archive(storage, inputs)
    result = await compiler.compile(archive, main=main, engine=engine, on_start=on_compile)
    missing_scan = result.status == "ok" and any(
        marker not in result.log for marker in scan_markers
    )
    if missing_scan:
        result = replace(result, status="error", pdf=None, synctex=None)
    # Исходники — для файлов из лога и контекста вокруг ошибок.
    sources = {file.path: file.content for file in files if file.content is not None}
    build, artifacts = await _read_result(result, sources, engine)
    if missing_scan:
        message = "Шаблон не подключил все страницы электронной копии. Проверьте раздел со сканами."
        build.errors.insert(0, _problem(message).model_dump())
    build.engine = engine
    build.inputs_hash = key
    build.vkr_source_revision = source_revision
    build.vkr_inputs_digest = digest
    build.pdf_name = pdf_name
    return build, False, artifacts


async def compile_snapshot(
    storage: Storage, compiler: CompilerClient, files: list[File], main: str, engine: Engine
) -> tuple[Build, bytes | None]:
    """Сборка снимка без записи в builds и без событий рабочей сборки."""
    problem = find_input_problem(files, main)
    if problem is not None:
        return _failure(engine, problem.message), None
    try:
        inputs = await asyncio.to_thread(_build_inputs, files, [])
        archive = await pack_input_archive(storage, inputs)
        result = await compiler.compile(archive, main=main, engine=engine)
    except CompilerError:
        return _failure(engine, "Компилятор сейчас недоступен. Попробуйте позже."), None
    except BlobNotFoundError:
        return _failure(engine, "Потерян файл, подключённый к черновой сборке."), None
    sources = {file.path: file.content for file in files if file.content is not None}
    build, artifacts = await _read_result(result, sources, engine)
    return build, artifacts.pdf


async def _problem_key(
    compiler: CompilerClient, files: list[File], engine: Engine, main: str, document: BuildDocument
) -> str | None:
    """Ключ кэша сборки, которую не отправили компилятору (find_input_problem): по нему
    проверки (9.1) найдут её итог и не будут ставить новую сборку тех же файлов. Компилятор
    не ответил — None: сама такая сборка его не ждёт."""
    try:
        version = await compiler.version()
    except CompilerError:
        return None
    inputs = await asyncio.to_thread(lambda: [build_input(file) for file in files])
    return inputs_hash(inputs, engine=engine, main=main, version=version, document=document)


def _failure(engine: Engine, message: str) -> Build:
    """Итог сборки, которую не удалось провести, с сообщением для пользователя."""
    return Build(status="error", engine=engine, errors=[_problem(message).model_dump()])


def _problem(message: str) -> BuildError:
    return BuildError(file=None, line=None, message=message, context="", severity="error")


def build_input(file: File) -> BuildInput:
    if file.kind == "text":
        text = (file.content or "").encode()
        return BuildInput(file.path, hashlib.sha256(text).hexdigest(), text)
    # Бинарный файл: в files лежит только sha256 содержимого из Storage.
    assert file.blob_sha256 is not None
    return BuildInput(file.path, file.blob_sha256, None)


def _build_inputs(files: list[File], extra: list[tuple[str, bytes]]) -> list[BuildInput]:
    inputs = [build_input(file) for file in files]
    inputs.extend(BuildInput(path, hashlib.sha256(data).hexdigest(), data) for path, data in extra)
    return inputs


async def _release_connection(session: AsyncSession) -> None:
    """Завершает транзакцию, и соединение возвращается в пул.

    Сборка с очередью идёт до нескольких минут — держать всё это время соединение из
    общего пула нельзя. Именно commit, а не rollback: rollback сбросил бы загруженные
    объекты, а подгрузить их заново в async нельзя.
    """
    await session.commit()


async def _find_cached(
    session: AsyncSession,
    storage: Storage,
    project_id: uuid.UUID,
    document: BuildDocument,
    key: str,
) -> Build | None:
    """Последняя успешная сборка проекта с тем же ключом, если все её файлы ещё в Storage."""
    build = await session.scalar(
        select(Build)
        .where(
            Build.project_id == project_id,
            Build.document == document,
            Build.inputs_hash == key,
            Build.status == "ok",
        )
        .order_by(Build.created_at.desc())
        .limit(1)
    )
    if build is None or build.pdf_sha256 is None:
        return None
    # Хранилище могли очистить (например, в dev) — тогда собираем заново.
    artifacts = (build.pdf_sha256, build.log_sha256, build.synctex_sha256)
    for sha256 in artifacts:
        if sha256 is not None and not await storage.exists(sha256):
            return None
    return build


async def pack_input_archive(storage: Storage, inputs: list[BuildInput]) -> bytes:
    files = [
        (item.path, item.text if item.text is not None else await storage.get(item.sha256))
        for item in inputs
    ]
    # Упаковка проекта до 200 МБ — работа процессора, не для потока API.
    return await asyncio.to_thread(pack_project, files)


def _compiler_failure_message(project_id: uuid.UUID, error: CompilerError) -> str:
    """Пишет сбой компилятора в лог и возвращает сообщение для пользователя."""
    if isinstance(error, CompilerUnavailableError):
        logger.warning("compiler_unavailable", project_id=str(project_id), reason=str(error))
        return COMPILER_UNAVAILABLE_MESSAGE
    if isinstance(error, CompilerRejectedError):
        # Бэкенд проверяет запрос заранее — значит, проверки разошлись с компилятором.
        logger.error(
            "compiler_rejected_build",
            project_id=str(project_id),
            status=error.status,
            code=error.code,
            locs=error.locs,
        )
    else:
        logger.error("compiler_bad_response", project_id=str(project_id), reason=str(error))
    return INTERNAL_MESSAGE


async def _read_result(
    result: CompileResult, sources: dict[str, str], engine: Engine
) -> tuple[Build, _Artifacts]:
    """Разбирает лог и возвращает строку builds без проекта, ключа и ссылок на файлы,
    а сами файлы — отдельно: в Storage их кладёт _finish."""
    status = result.status
    # Лог бывает десятки МБ — разбор не для потока API.
    parsed = await asyncio.to_thread(parse_log, result.log, sources, engine)
    errors = list(parsed.errors)
    pdf = None
    if result.pdf is not None and len(result.pdf) > MAX_PDF_BYTES:
        status = "error"
        errors.insert(
            0,
            _problem(
                f"PDF получился больше {MAX_PDF_BYTES // MB} МБ. "
                "Уменьшите картинки: сожмите их или сохраните в JPEG."
            ),
        )
    elif result.pdf is not None:
        pdf = result.pdf
    elif status == "ok":
        # Компилятор так не отвечает (9.7), но успешная сборка без PDF попала бы в кэш.
        status = "error"
    if status == "timeout":
        errors.insert(
            0,
            _problem(
                f"Сборка не уложилась в {BUILD_TIMEOUT_S} секунд. Возможно, в документе "
                "бесконечный цикл или слишком много больших картинок."
            ),
        )
    build = Build(
        status=status,
        errors=[error.model_dump() for error in errors],
        # Страницы — только у PDF, который можно открыть. При ошибке TeX тоже пишет
        # «Output written … (N pages)», но PDF из этого не получился.
        pages=parsed.pages if pdf is not None else None,
        duration_ms=result.duration_ms,
    )
    return build, _Artifacts(pdf=pdf, log=result.log, synctex=result.synctex)


async def _finish(
    session: AsyncSession,
    storage: Storage,
    events: EventPublisher,
    build_id: uuid.UUID,
    result: Build,
    artifacts: _Artifacts,
    *,
    cached: bool,
) -> Build | None:
    """Кладёт новые файлы сборки в Storage, записывает итог в идущую сборку и шлёт
    build.finished. None — сборка уже не идёт: её посчитали зависшей (mark_stale_builds)
    или удалили вместе с проектом. Тогда итог не нужен и события нет: о зависшей сборке
    сообщила проверка; положенные файлы остаются ничьими, их уберёт уборка хранилища."""
    # Замок на blob держится до commit ниже: уборка не удалит файл раньше, чем на него
    # появится ссылка (architecture.md 5, «Уборка хранилища»).
    try:
        for field, data in (
            ("pdf_sha256", artifacts.pdf),
            ("log_sha256", artifacts.log),
            ("synctex_sha256", artifacts.synctex),
        ):
            if data is not None:
                setattr(result, field, await blob_locks.put_held(session, storage, data))
    except Exception:
        # Файлы не положить (например, кончилось место): сборка не должна висеть «идущей»
        # до проверки зависших — итог тот же, что у сбоя в коде.
        logger.exception("build_artifacts_not_stored", build_id=str(build_id))
        await session.rollback()
        result = _failure(result.engine, INTERNAL_MESSAGE)
    build = await session.scalar(
        update(Build)
        .where(Build.id == build_id, Build.status == "running")
        .values({field: getattr(result, field) for field in _RESULT_FIELDS})
        .returning(Build)
    )
    await session.commit()
    if build is None:
        logger.warning("build_result_dropped", build_id=str(build_id), status=result.status)
        return None
    _log_finished(build, cached=cached)
    await _publish_finished(events, build)
    return build


async def _publish_finished(events: EventPublisher, build: Build) -> None:
    """build.finished по записанному итогу; errors_count — ошибки без предупреждений."""
    data = BuildFinishedData(
        build_id=build.id,
        document=build.document,
        status=build.status,
        pages=build.pages,
        errors_count=sum(error["severity"] == "error" for error in build.errors),
    )
    await events.publish(build.project_id, EventType.BUILD_FINISHED, data)


async def _raise_if_project_gone(session: AsyncSession, error: IntegrityError) -> None:
    """Сборка идёт минутами, и проект за это время могли удалить: тогда — 404."""
    if _PROJECT_FK in str(error.orig):
        await session.rollback()
        raise AppError(
            ErrorCode.NOT_FOUND, projects_service.PROJECT_NOT_FOUND_MESSAGE, 404
        ) from None


def _log_finished(build: Build, *, cached: bool) -> None:
    logger.info(
        "build_finished",
        project_id=str(build.project_id),
        build_id=str(build.id),
        status=build.status,
        cached=cached,
        duration_ms=build.duration_ms,
    )


async def synctex_edit(
    storage: Storage,
    compiler: CompilerClient | None,
    build: Build,
    *,
    page: int,
    x: float,
    y: float,
) -> SyncTexEditOut:
    """Ctrl+клик в PDF: что написано в этом месте страницы (architecture.md 9.1, «SyncTeX»).

    Не текст студента — source: null. Нет SyncTeX у сборки — 404, компилятор не ответил — 500.
    """
    synctex = await _synctex_file(storage, build)
    try:
        return await _synctex_compiler(compiler).synctex_edit(synctex, page=page, x=x, y=y)
    except CompilerError as error:
        raise _synctex_failure(build.id, error) from error


async def synctex_view(
    storage: Storage, compiler: CompilerClient | None, build: Build, *, path: str, line: int
) -> SyncTexViewOut:
    """Позиция курсора в PDF: прямоугольники строки файла (architecture.md 9.1, «SyncTeX»).

    Строки нет в PDF — пустой список. Нет SyncTeX у сборки — 404, компилятор не ответил — 500.
    """
    synctex = await _synctex_file(storage, build)
    try:
        return await _synctex_compiler(compiler).synctex_view(synctex, path=path, line=line)
    except CompilerError as error:
        raise _synctex_failure(build.id, error) from error


async def verified_source_page(
    storage: Storage,
    compiler: CompilerClient | None,
    build: Build,
    *,
    path: str,
    start_line: int,
    end_line: int,
) -> int | None:
    """Ищет заголовок, проверяя обратный переход в его строки вместо ближайшего текста."""
    if (
        compiler is None
        or build.status != "ok"
        or build.pdf_sha256 is None
        or build.synctex_sha256 is None
        or not await storage.exists(build.pdf_sha256)
    ):
        return None
    try:
        synctex = await storage.get(build.synctex_sha256)
        verified = await verified_source_pages(
            compiler, synctex, build.pages, path, start_line, end_line
        )
        return next(iter(verified)) if len(verified) == 1 else None
    except (BlobNotFoundError, CompilerError):
        return None


async def verified_source_pages(
    compiler: CompilerClient,
    synctex: bytes,
    pages: int | None,
    path: str,
    start_line: int,
    end_line: int,
) -> set[int]:
    """Страницы с подтверждённым обратным переходом в указанные строки."""
    boxes_by_page: dict[int, list[SyncTexBox]] = {}
    for line in sorted({start_line, (start_line + end_line) // 2, end_line}):
        view = await compiler.synctex_view(synctex, path=path, line=line)
        for box in view.boxes:
            if box.page < 1 or (pages is not None and box.page > pages):
                continue
            boxes = boxes_by_page.setdefault(box.page, [])
            if box not in boxes and len(boxes) < 3:
                boxes.append(box)
    # Редкий заголовок, отмеченный во многих местах, требует более точного сопоставления.
    if len(boxes_by_page) > 3:
        return set()
    verified: set[int] = set()
    for page, boxes in boxes_by_page.items():
        for box in boxes:
            x, y = box.x + box.width / 2, box.y + box.height / 2
            if not (0 <= x <= 14_400 and 0 <= y <= 14_400):
                continue
            source = (await compiler.synctex_edit(synctex, page=page, x=x, y=y)).source
            if source is not None and source.path == path and start_line <= source.line <= end_line:
                verified.add(page)
                break
    return verified


async def _synctex_file(storage: Storage, build: Build) -> bytes:
    """output.synctex.gz сборки. У сборки из кэша это файл исходной сборки — он подходит.

    Нет файла: до компилятора дело не дошло, TeX его не записал или хранилище очистили.
    """
    if build.synctex_sha256 is None:
        raise AppError(ErrorCode.NOT_FOUND, SYNCTEX_MISSING_MESSAGE, 404)
    try:
        return await storage.get(build.synctex_sha256)
    except BlobNotFoundError:
        raise AppError(ErrorCode.NOT_FOUND, SYNCTEX_MISSING_MESSAGE, 404) from None


def _synctex_compiler(compiler: CompilerClient | None) -> CompilerClient:
    # Клиента нет, только если API запущен без lifespan — так компилятор тоже не ответит.
    if compiler is None:
        raise CompilerUnavailableError("Клиент компилятора не создан")
    return compiler


def _synctex_failure(build_id: uuid.UUID, error: CompilerError) -> AppError:
    """Пишет сбой запроса SyncTeX в лог и возвращает ошибку 500 для студента."""
    if isinstance(error, CompilerUnavailableError):
        logger.warning("synctex_compiler_unavailable", build_id=str(build_id), reason=str(error))
        return AppError(ErrorCode.INTERNAL, SYNCTEX_UNAVAILABLE_MESSAGE, 500)
    if isinstance(error, CompilerRejectedError) and error.status == 413:
        # Так будет с каждым запросом этой сборки — это не сбой, а предел (9.7).
        logger.warning("synctex_too_large", build_id=str(build_id))
        return AppError(ErrorCode.INTERNAL, SYNCTEX_TOO_LARGE_MESSAGE, 500)
    if isinstance(error, CompilerRejectedError):
        # Поля бэкенд проверяет заранее, а файл SyncTeX сделал сам компилятор.
        logger.error(
            "synctex_rejected",
            build_id=str(build_id),
            status=error.status,
            code=error.code,
            locs=error.locs,
        )
    else:
        logger.error("synctex_bad_response", build_id=str(build_id), reason=str(error))
    return AppError(ErrorCode.INTERNAL, INTERNAL_MESSAGE, 500)
