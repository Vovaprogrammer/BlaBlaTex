"""Проекты, дерево и файлы проекта. Проект создаётся из шаблона через модуль шаблонов."""

import re
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import Annotated, get_args
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import StreamingResponse
from starlette.datastructures import FormData, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from app.core.db import DbSession
from app.core.errors import TEXT_CONTENT, AppError, ErrorCode, ErrorResponse, request_error
from app.core.events import EventsDep
from app.core.http import content_disposition
from app.core.pagination import PAGE_DEFAULT_LIMIT, PageLimit
from app.core.storage import StorageDep, read_chunks
from app.modules.auth.dependencies import CurrentUser, has_credentials, unauthorized
from app.modules.projects import defense, export, history, scans, service
from app.modules.projects.dependencies import (
    BrowserOwnedProject,
    OwnedChangeset,
    OwnedProject,
    SharedDir,
    UserWriter,
)
from app.modules.projects.models import Changeset, File, Project
from app.modules.projects.paths import BINARY_FILE_TYPES, SPEECH_PATH
from app.modules.projects.schemas import (
    LOCKED_RESPONSES,
    ChangesetDiff,
    ChangesetList,
    ChangesetOut,
    DefenseInit,
    DefenseMaterials,
    FileInfo,
    FilePath,
    FileTree,
    FolderCreate,
    MoveRequest,
    ProjectCreate,
    ProjectList,
    ProjectOut,
    ProjectUpdate,
    RevertConflictResponse,
    UploadResult,
)
from app.modules.projects.tools import TemplateGuide
from app.modules.projects.vkr_schemas import (
    ScanMime,
    ScanSlot,
    VkrData,
    VkrDataPatch,
    VkrScanList,
    VkrScanOut,
)
from app.modules.templates import service as templates_service
from app.modules.templates.dependencies import Templates

router = APIRouter(prefix="/projects", tags=["projects"])

ETAG_HEADER = {
    "ETag": {
        "description": 'Версия файла в кавычках, например "7"',
        "schema": {"type": "string"},
    }
}
DOWNLOAD_HEADERS = {
    **ETAG_HEADER,
    "Content-Disposition": {
        "description": "inline и имя файла; русское имя — в filename* (UTF-8)",
        "schema": {"type": "string"},
    },
}
EXPORT_RESPONSES = {
    200: {
        "description": "Исходники проекта архивом",
        "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}},
        "headers": {
            "Content-Disposition": {
                "description": "attachment и имя отчёта, например ЛР3_Чистяков.zip; "
                "русское имя — в filename* (UTF-8)",
                "schema": {"type": "string"},
            }
        },
    }
}
# Ответ GET файла: текст или один из бинарных типов 9.8.
FILE_CONTENT = {
    **TEXT_CONTENT,
    **{
        mime: {"schema": {"type": "string", "format": "binary"}}
        for mime in sorted(set(BINARY_FILE_TYPES.values()))
    },
}
# Тело загрузки описано вручную: форму разбирает сам маршрут, с лимитами 9.8, а не FastAPI.
UPLOAD_BODY = {
    "required": True,
    "content": {
        "multipart/form-data": {
            "schema": {
                "type": "object",
                "required": ["files"],
                "properties": {
                    "files": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "contentMediaType": "application/octet-stream",
                        },
                        "description": "Файлы: поле повторяется для каждого файла",
                    },
                    "dir": {
                        "type": "string",
                        "default": "",
                        "description": "Папка назначения; пусто — корень проекта",
                    },
                },
            }
        }
    },
}
SCAN_UPLOAD_BODY = {
    "required": True,
    "content": {
        "multipart/form-data": {
            "schema": {
                "type": "object",
                "required": ["file"],
                "properties": {
                    "file": {"type": "string", "contentMediaType": "application/octet-stream"},
                },
            },
        },
    },
}
SCAN_DOWNLOAD_RESPONSES = {
    200: {
        "description": "Подписанный скан",
        "headers": {
            "Content-Disposition": {
                "description": "attachment с именем файла",
                "schema": {"type": "string"},
            },
        },
        "content": {mime: FILE_CONTENT[mime] for mime in get_args(ScanMime)},
    },
}


# Версия в ETag и If-Match: число в кавычках. Не больше 18 цифр — влезает в int64.
_ETAG = re.compile(r'"([0-9]{1,18})"')
# В файлах — текст пользователя: браузер не должен угадывать по нему тип
# и открывать, например, page.html как HTML.
_NO_SNIFF = {"X-Content-Type-Options": "nosniff"}


def _project_out(project: Project) -> ProjectOut:
    return ProjectOut.model_validate(project, from_attributes=True)


def _changeset_out(changeset: Changeset, *, reverted_by: UUID | None) -> ChangesetOut:
    return ChangesetOut(
        id=changeset.id,
        author=changeset.author,
        message=changeset.message,
        run_id=changeset.run_id,
        reverts_id=changeset.reverts_id,
        reverted_by=reverted_by,
        created_at=changeset.created_at,
        updated_at=changeset.updated_at,
    )


def _file_info(file: File) -> FileInfo:
    return FileInfo.model_validate(file, from_attributes=True)


def _etag(file: File) -> str:
    return f'"{file.version}"'


def _expected_version(if_match: str | None) -> int | None:
    if if_match is None:
        return None
    match = _ETAG.fullmatch(if_match.strip())
    if match is None:
        raise request_error(["header", "if-match"], 'Ожидается версия в кавычках, например "7"')
    return int(match.group(1))


def _create_only(if_none_match: str | None) -> bool:
    if if_none_match is None:
        return False
    if if_none_match.strip() != "*":
        raise request_error(["header", "if-none-match"], "Поддерживается только значение *")
    return True


async def _read_text(request: Request) -> str:
    """Тело запроса как текст UTF-8. Читается кусками: больше лимита в память не попадёт.

    Без cookie сессии и токена — сразу 401: войти нечем, и дочитывать до 2 МБ незачем.
    """
    if not has_credentials(request):
        raise unauthorized()
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > service.TEXT_FILE_MAX_BYTES:
            raise service.file_too_large()
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        raise request_error(["body"], "Текст должен быть в кодировке UTF-8") from None


# Зависимость, объявленная в маршруте первой, выполняется до входа и поиска проекта:
# пока медленный клиент присылает до 2 МБ, соединение с базой ещё не занято.
TextBody = Annotated[str, Depends(_read_text)]


class _UploadParser(MultiPartParser):
    """Разбор multipart из Starlette, но в памяти — только первые 64 КБ каждого файла,
    остальное сразу во временный файл на диске (у Starlette — до 1 МБ на файл)."""

    spool_max_size = 64 * 1024


@dataclass(frozen=True)
class UploadForm:
    folder: str
    files: list[service.IncomingFile]


def _upload_too_large() -> AppError:
    return AppError(
        ErrorCode.PAYLOAD_TOO_LARGE,
        f"За один раз можно загрузить до {service.PROJECT_MAX_BYTES // service.MB} МБ",
        413,
    )


async def _limited(
    stream: AsyncIterator[bytes], max_bytes: int, too_large: Callable[[], AppError]
) -> AsyncIterator[bytes]:
    """Тело запроса, которое обрывается, как только пришло больше лимита загрузки."""
    received = 0
    async with aclosing(stream):
        async for chunk in stream:
            received += len(chunk)
            if received > max_bytes:
                raise too_large()
            yield chunk


@asynccontextmanager
async def _upload_form(
    request: Request,
    *,
    max_bytes: int,
    max_files: int,
    max_fields: int,
    too_large: Callable[[], AppError],
) -> AsyncIterator[FormData]:
    """Ограничивает multipart до чтения всего запроса и закрывает временные файлы."""
    if not has_credentials(request):
        raise unauthorized()
    if not request.headers.get("content-type", "").startswith("multipart/form-data"):
        raise service.upload_error(
            ["header", "content-type"], "Файлы отправляются как multipart/form-data"
        )
    length = request.headers.get("content-length", "")
    length = length.lstrip("0")
    if (
        length.isascii()
        and length.isdecimal()
        and (len(length) > len(str(max_bytes)) or int(length) > max_bytes)
    ):
        raise too_large()
    # aclosing: если разбор оборвётся раньше конца тела, поток запроса закроется сразу.
    async with aclosing(_limited(request.stream(), max_bytes, too_large)) as body:
        parser = _UploadParser(
            request.headers,
            body,
            max_files=max_files,
            max_fields=max_fields,
            max_part_size=4096,
        )
        try:
            form = await parser.parse()
        except MultiPartException as error:
            # У Starlette текст ошибки — единственный признак, что превышен лимит файлов.
            message = "Не удалось прочитать файлы из запроса"
            if error.message.startswith("Too many files"):
                message = (
                    "В запросе может быть только один файл"
                    if max_files == 1
                    else f"За один раз можно загрузить не больше {max_files} файлов"
                )
            raise service.upload_error(["body"], message) from None
    try:
        yield form
    finally:
        await form.close()


async def _read_upload(request: Request) -> AsyncIterator[UploadForm]:
    """Форма загрузки: временные файлы и папка назначения."""
    async with _upload_form(
        request,
        max_bytes=service.UPLOAD_REQUEST_MAX_BYTES,
        max_files=service.UPLOAD_MAX_FILES,
        max_fields=10,
        too_large=_upload_too_large,
    ) as form:
        # Файлы под другим именем поля (например, files[]) молча не потеряются.
        for key, value in form.multi_items():
            if key != "files" and isinstance(value, UploadFile):
                raise service.upload_error(["body", key], "Файлы передаются в поле files")
        files: list[service.IncomingFile] = []
        for index, item in enumerate(form.getlist("files")):
            if not isinstance(item, UploadFile):
                raise service.upload_error(["body", "files", index], "Ожидается файл")
            files.append(service.IncomingFile(item.filename or "", item.file, item.size or 0))
        folder = form.get("dir", "")
        if not isinstance(folder, str):
            raise service.upload_error(["body", "dir"], "Ожидается путь папки")
        yield UploadForm(folder, files)


async def _read_scan_upload(request: Request) -> AsyncIterator[service.IncomingFile]:
    async with _upload_form(
        request,
        max_bytes=service.UPLOAD_FILE_MAX_BYTES + service.MB,
        max_files=1,
        max_fields=0,
        too_large=scans.scan_too_large,
    ) as form:
        item = form.get("file")
        if not isinstance(item, UploadFile):
            raise request_error(["body", "file"], "Скан передаётся в поле file")
        yield service.IncomingFile(item.filename or "", item.file, item.size or 0)


# Как TextBody: объявляется в маршруте первым, база не занята, пока приходят файлы.
UploadBody = Annotated[UploadForm, Depends(_read_upload)]
ScanUploadBody = Annotated[service.IncomingFile, Depends(_read_scan_upload)]


@router.get("")
async def list_projects(user: CurrentUser, session: DbSession) -> ProjectList:
    """Проекты текущего пользователя, недавно изменённые — первыми."""
    projects = await service.list_projects(session, user.id)
    return ProjectList(items=[_project_out(project) for project in projects])


@router.post("", status_code=201)
async def create_project(
    body: ProjectCreate, user: CurrentUser, session: DbSession, templates: Templates
) -> ProjectOut:
    """Создаёт проект из шаблона: с его файлами, kind, движком и главным файлом.

    Поля проверяются по шаблону: неизвестное, пропущенное обязательное или неверное
    значение — 422 с ключом поля в loc; непереданное поле с default получает default.
    Нет такого шаблона — 422 у template_slug.
    """
    project = await templates_service.create_project(session, user.id, body, templates)
    return _project_out(project)


@router.get("/{pid}")
async def get_project(project: OwnedProject) -> ProjectOut:
    return _project_out(project)


@router.get("/{pid}/vkr")
async def get_vkr(project: OwnedProject) -> VkrData:
    """Титул и черновик задания ВКР."""
    return service.get_vkr_data(project)


@router.patch(
    "/{pid}/vkr",
    responses={**LOCKED_RESPONSES, 409: {"model": ErrorResponse, "description": "Список изменён"}},
)
async def update_vkr(
    body: VkrDataPatch,
    project: OwnedProject,
    session: DbSession,
    templates: Templates,
    events: EventsDep,
) -> VkrData:
    """Сохраняет переданные поля титула и задания ВКР."""
    return await templates_service.update_vkr(session, events, project, body, templates)


@router.post("/{pid}/vkr/defense", responses=LOCKED_RESPONSES)
async def initialize_defense(
    project: OwnedProject,
    session: DbSession,
    events: EventsDep,
    templates: Templates,
    body: DefenseInit | None = None,
) -> DefenseMaterials:
    """Создаёт недостающие исходники презентации, раздатки и доклада."""
    return await defense.initialize(session, project, events, templates, body or DefenseInit())


@router.get(
    "/{pid}/vkr/defense/speech",
    response_class=Response,
    responses={
        200: {
            "description": "Текст доклада",
            "headers": {
                **ETAG_HEADER,
                "Content-Disposition": {
                    "description": "attachment с именем speech.md",
                    "schema": {"type": "string"},
                },
            },
            "content": TEXT_CONTENT,
        }
    },
)
async def download_speech(project: OwnedProject, session: DbSession) -> Response:
    """Скачивает сохранённый текст доклада."""
    service.require_vkr(project)
    file = await service.read_text_file(session, project.id, SPEECH_PATH)
    return Response(
        file.content,
        media_type="text/plain",
        headers={
            **_NO_SNIFF,
            "ETag": _etag(file),
            "Content-Disposition": content_disposition(
                PurePosixPath(SPEECH_PATH).name, attachment=True
            ),
        },
    )


@router.get("/{pid}/vkr/scans")
async def list_vkr_scans(project: BrowserOwnedProject, session: DbSession) -> VkrScanList:
    """Загруженные подписанные сканы ВКР. Только с сайта."""
    return VkrScanList(
        items=[VkrScanOut.model_validate(scan) for scan in await scans.list_scans(session, project)]
    )


@router.put(
    "/{pid}/vkr/scans/{slot}",
    responses=LOCKED_RESPONSES,
    openapi_extra={"requestBody": SCAN_UPLOAD_BODY},
)
async def put_vkr_scan(
    form: ScanUploadBody,
    project: BrowserOwnedProject,
    slot: ScanSlot,
    session: DbSession,
    storage: StorageDep,
) -> VkrScanOut:
    """Загружает или заменяет скан на выбранной позиции. Только с сайта."""
    scan = await scans.save_scan(session, storage, project, slot, form)
    return VkrScanOut.model_validate(scan)


@router.get("/{pid}/vkr/scans/{slot}", response_class=Response, responses=SCAN_DOWNLOAD_RESPONSES)
async def download_vkr_scan(
    project: BrowserOwnedProject, slot: ScanSlot, session: DbSession, storage: StorageDep
) -> Response:
    """Отдаёт подписанный скан файлом. Только с сайта."""
    scan, stream = await scans.open_scan(session, storage, project, slot)
    headers = {
        "Content-Disposition": content_disposition(scan.filename, attachment=True),
        "Content-Length": str(scan.size),
        "Cache-Control": "no-store",
        **_NO_SNIFF,
    }
    return StreamingResponse(stream, media_type=scan.mime, headers=headers)


@router.delete("/{pid}/vkr/scans/{slot}", status_code=204, responses=LOCKED_RESPONSES)
async def delete_vkr_scan(
    project: BrowserOwnedProject, slot: ScanSlot, session: DbSession, storage: StorageDep
) -> None:
    """Удаляет скан с выбранной позиции. Только с сайта."""
    await scans.delete_scan(session, storage, project, slot)


@router.get("/{pid}/template-guide")
async def get_template_guide(project: OwnedProject, templates: Templates) -> TemplateGuide:
    """Справка шаблона для агента: разделы и что в них писать, правила шаблона, поля проекта
    с макросами и макросы класса. То же, что get_template_guide у ИИ на сайте (9.4): агент
    по токену пишет отчёт по тем же правилам. Шаблона проекта больше нет — 404."""
    template = templates.get(project.template_slug)
    if template is None:
        raise AppError(ErrorCode.NOT_FOUND, templates_service.TEMPLATE_GONE_MESSAGE, 404)
    return templates_service.template_guide(template.manifest, project.fields)


@router.patch("/{pid}", responses=LOCKED_RESPONSES)
async def update_project(
    body: ProjectUpdate,
    project: OwnedProject,
    session: DbSession,
    templates: Templates,
    events: EventsDep,
) -> ProjectOut:
    """Меняет название или поля шаблона; fields заменяются целиком и проверяются по шаблону."""
    project = await templates_service.update_project(session, events, project, body, templates)
    return _project_out(project)


@router.delete("/{pid}", status_code=204, responses=LOCKED_RESPONSES)
async def delete_project(project: OwnedProject, session: DbSession, storage: StorageDep) -> None:
    """Удаляет проект со всеми файлами."""
    await scans.delete_project(session, storage, project)


@router.get("/{pid}/tree")
async def get_tree(project: OwnedProject, session: DbSession) -> FileTree:
    """Все файлы и папки проекта, по пути."""
    files = await service.list_files(session, project.id)
    return FileTree(items=[_file_info(file) for file in files])


@router.get("/{pid}/export.zip", response_class=Response, responses=EXPORT_RESPONSES)
async def export_project(
    project: BrowserOwnedProject,
    session: DbSession,
    storage: StorageDep,
    shared_dir: SharedDir,
    with_materials: Annotated[
        bool,
        Query(
            description=(
                "1 — ещё и методички, задания и ноутбуки из materials/: "
                ".pdf .docx .pptx .xlsx .ipynb"
            )
        ),
    ] = False,
) -> StreamingResponse:
    """Исходники архивом, который собирается и вне BlaBlaTex (architecture.md 9.1): то, что
    уходит в сборку, класс оформления и «Как собрать.txt». Только с сайта.

    Имя — «ЛР3_Чистяков.zip» по данным сейчас: архив собирается в момент запроса.
    """
    name = await templates_service.project_report_name(session, project)
    archive, size = await export.build_archive(
        session, storage, project, shared_dir=shared_dir, with_materials=with_materials
    )
    headers = {
        "Content-Disposition": content_disposition(f"{name}.zip", attachment=True),
        "Content-Length": str(size),
        **_NO_SNIFF,
    }
    return StreamingResponse(read_chunks(archive), media_type="application/zip", headers=headers)


@router.get(
    "/{pid}/files/{path:path}",
    response_class=Response,
    responses={
        200: {
            "description": "Содержимое файла как есть",
            "headers": DOWNLOAD_HEADERS,
            "content": FILE_CONTENT,
        }
    },
)
async def read_file(
    project: OwnedProject, path: FilePath, session: DbSession, storage: StorageDep
) -> Response:
    """Файл как есть; ETag — его версия. Нет файла или это папка — 404.

    Текстовый — в UTF-8, бинарный — потоком с типом, определённым при загрузке;
    у SVG ещё Content-Security-Policy: sandbox.
    """
    file = await service.read_file(session, project.id, path)
    # Заголовки ставим на сам ответ: заголовки параметра response к возвращённому Response
    # не попадут.
    headers = {
        "ETag": _etag(file),
        "Content-Disposition": content_disposition(PurePosixPath(file.path).name),
        **_NO_SNIFF,
    }
    if file.kind == "text":
        return Response(file.content, media_type="text/plain", headers=headers)
    # Скрипт внутри SVG не выполнится, даже если открыть картинку по прямой ссылке.
    # PDF так не закрыть: встроенный просмотрщик Chrome с этим заголовком его не показывает.
    if file.mime == "image/svg+xml":
        headers["Content-Security-Policy"] = "sandbox"
    stream = await service.open_binary(storage, file)
    headers["Content-Length"] = str(file.size)
    return StreamingResponse(stream, media_type=file.mime, headers=headers)


@router.put(
    "/{pid}/files/{path:path}",
    openapi_extra={"requestBody": {"required": True, "content": TEXT_CONTENT}},
    responses={
        200: {"description": "Файл обновлён", "headers": ETAG_HEADER},
        201: {"model": FileInfo, "description": "Файл создан", "headers": ETAG_HEADER},
        **LOCKED_RESPONSES,
    },
)
async def write_file(
    content: TextBody,
    project: OwnedProject,
    path: FilePath,
    response: Response,
    session: DbSession,
    writer: UserWriter,
    if_match: Annotated[
        str | None, Header(description='Версия, которую правили, например "7"')
    ] = None,
    if_none_match: Annotated[
        str | None, Header(description="* — создать файл, только если его ещё нет")
    ] = None,
) -> FileInfo:
    """Записывает текст файла; тело запроса — сам текст в UTF-8.

    Промежуточные папки создаются сами. Версия не совпала с If-Match — 412 file_conflict
    с current_version; файл уже есть при If-None-Match: * — 409 already_exists.
    Без этих заголовков файл записывается без проверки версии. Тип файла не из 9.8 — 415;
    файл больше 2 МБ или проект больше 200 МБ — 413. Сгенерированный файл (role=generated,
    например meta.tex) — 403, даже с If-Match или If-None-Match. Новый файл в materials/ —
    материал (role=material).
    """
    expected_version = _expected_version(if_match)
    create_only = _create_only(if_none_match)
    file, created = await service.write_text_file(
        session,
        writer,
        project.id,
        path,
        content,
        expected_version=expected_version,
        create_only=create_only,
    )
    # Возвращаем модель, а не Response, поэтому статус и заголовок из response применятся.
    response.status_code = 201 if created else 200
    response.headers["ETag"] = _etag(file)
    return _file_info(file)


@router.delete("/{pid}/files/{path:path}", status_code=204, responses=LOCKED_RESPONSES)
async def delete_file(
    project: OwnedProject, path: FilePath, session: DbSession, writer: UserWriter
) -> None:
    """Удаляет файл или папку со всем содержимым.

    Сгенерированный файл (role=generated, например meta.tex) и папку с ним — 403.
    """
    await service.delete_path(session, writer, project.id, path)


@router.post("/{pid}/folders", status_code=201, responses=LOCKED_RESPONSES)
async def create_folder(
    body: FolderCreate, project: OwnedProject, session: DbSession, writer: UserWriter
) -> FileInfo:
    """Создаёт папку; недостающие папки над ней создаются сами. Путь уже занят — 409."""
    folder = await service.create_folder(session, writer, project.id, body.path)
    return _file_info(folder)


@router.post(
    "/{pid}/upload", openapi_extra={"requestBody": UPLOAD_BODY}, responses=LOCKED_RESPONSES
)
async def upload(
    form: UploadBody,
    project: OwnedProject,
    session: DbSession,
    storage: StorageDep,
    writer: UserWriter,
) -> UploadResult:
    """Загружает файлы в папку dir; в materials/ они становятся материалами.

    Всё или ничего: не подошёл один файл — не сохраняется ни один, ошибка называет его
    (details.path). Файл по этому пути уже есть — заменяется, версия растёт.
    Тип — по расширению и содержимому (415); файл больше 20 МБ, текстовый больше 2 МБ,
    проект больше 200 МБ — 413; meta.tex — 403; на месте файла папка — 409.
    """
    checked = await service.check_uploads(form.folder, form.files)
    files = await service.save_uploads(session, storage, writer, project.id, checked)
    return UploadResult(items=[_file_info(file) for file in files])


@router.post("/{pid}/move", responses=LOCKED_RESPONSES)
async def move(
    body: MoveRequest, project: OwnedProject, session: DbSession, writer: UserWriter
) -> FileInfo:
    """Перемещает или переименовывает файл или папку вместе с вложенными.

    Новый путь занят — 409; папку внутрь неё самой — 422; текстовый файл в тип не из 9.8 —
    415, картинку или документ в другой тип — тоже 415; сгенерированный файл (role=generated,
    например meta.tex) и папку с ним — 403. Версии файлов не меняются, а роль — по новому
    пути: перенесённое в materials/ становится материалом, из неё — обычным файлом.
    """
    moved = await service.move_path(session, writer, project.id, body.from_, body.to)
    return _file_info(moved)


@router.get("/{pid}/changesets")
async def list_changesets(
    project: OwnedProject,
    session: DbSession,
    before: Annotated[
        UUID | None, Query(description="id последнего changeset предыдущей страницы")
    ] = None,
    limit: PageLimit = PAGE_DEFAULT_LIMIT,
) -> ChangesetList:
    """История правок проекта: changesets, в которых что-то записано, новые первыми.

    Следующая страница — before=<id последнего в списке>; такого changeset в истории
    проекта нет — 422.
    """
    items, has_more = await service.list_changesets(session, project.id, before=before, limit=limit)
    reverts = await history.current_reverts(session, [item.id for item in items])
    return ChangesetList(
        items=[_changeset_out(item, reverted_by=reverts.get(item.id)) for item in items],
        has_more=has_more,
    )


# Changeset адресуется сам по себе, без проекта в пути: /changesets/{cid}/...
changesets_router = APIRouter(prefix="/changesets", tags=["changesets"])


@changesets_router.get("/{cid}/diff")
async def changeset_diff(changeset: OwnedChangeset, session: DbSession) -> ChangesetDiff:
    """Что изменил changeset: unified diff текстовых файлов, перенос, создание и удаление.

    Текст больше 512 КБ и всё, что не поместилось в 2 МБ ответа, — too_large без diff.
    """
    files = await history.changeset_diff(session, changeset.id)
    reverts = await history.current_reverts(session, [changeset.id])
    return ChangesetDiff(
        changeset=_changeset_out(changeset, reverted_by=reverts.get(changeset.id)), files=files
    )


@changesets_router.post(
    "/{cid}/revert",
    status_code=201,
    responses={
        409: {"model": RevertConflictResponse, "description": "Файлы мешают откату"},
        **LOCKED_RESPONSES,
    },
)
async def revert_changeset(
    changeset: OwnedChangeset, session: DbSession, writer: UserWriter
) -> ChangesetOut:
    """Возвращает файлы к виду до changeset новым changeset — откатом.

    Всё или ничего: файл изменили после changeset или его место занято — 409
    revert_conflict со списком файлов, ничего не меняется; откатывать нечего — 409
    с пустым списком. Создание проекта и meta.tex не откатываются — 403.
    """
    # Автор отката — всегда user (раздел 5), даже по токену агента: в истории это откат
    # студента, а не правка агента.
    reverted = await service.revert_changeset(session, replace(writer, author="user"), changeset)
    # Откат только что создан: его самого ещё никто не откатил.
    return _changeset_out(reverted, reverted_by=None)
