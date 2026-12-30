"""Инструменты MCP-сервера со стандартным транспортом stdio."""

import asyncio
import json
import logging
import re
import unicodedata
from collections.abc import Awaitable, Callable
from functools import wraps
from importlib.resources import files
from urllib.parse import quote
from uuid import UUID

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from blablatex_mcp.client import APIError, BlaBlaTexClient
from blablatex_mcp.local_files import (
    InputError,
    load_materials,
    require_secure_files,
    save_pdf,
    validate_project_path,
)
from blablatex_mcp.responses import ResultPages

# SDK на INFO пишет аргументы и сообщения API; они могут содержать данные пользователя.
logging.getLogger("mcp.server.mcpserver.server").setLevel(logging.WARNING)
instructions = files("blablatex_mcp").joinpath("lab-report.md").read_text(encoding="utf-8")
server = MCPServer("BlaBlaTex", version="0.1.0", instructions=instructions)
result_pages = ResultPages()


def safe_tool[**P, T](func: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
    """Вернуть модели только явно безопасные ошибки без traceback."""

    @wraps(func)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
        try:
            return await func(*args, **kwargs)
        except (APIError, InputError) as error:
            raise ToolError(str(error)) from None
        except FileExistsError:
            raise ToolError("Файл уже существует; укажите overwrite=true для замены") from None
        except FileNotFoundError:
            raise ToolError("Локальный файл или папка не найдены") from None
        except OSError:
            raise ToolError("Нет доступа к локальному файлу или папке") from None
        except Exception:
            raise ToolError(
                "Не удалось выполнить инструмент. Проверьте настройки и повторите попытку."
            ) from None

    return wrapper


def compact(value: object) -> str:
    """Вернуть полный ответ или первую страницу снимка результата."""
    return result_pages.encode(value)


@server.tool()
@safe_tool
async def read_result(result_id: str, offset: int) -> str:
    """Дочитать длинный JSON-ответ: передать result_id и next_offset предыдущей страницы."""
    return result_pages.page(result_id, offset)


def project_url(project_id: str) -> str:
    """Не позволять подменять адрес REST произвольным путём."""
    try:
        return f"projects/{UUID(project_id)}"
    except ValueError:
        raise InputError("Некорректный идентификатор проекта") from None


@server.tool()
@safe_tool
async def get_profile() -> str:
    """Получить профиль студента."""
    async with BlaBlaTexClient() as client:
        return compact((await client.request("GET", "profile")).json())


@server.tool()
@safe_tool
async def list_templates() -> str:
    """Получить список доступных шаблонов."""
    async with BlaBlaTexClient() as client:
        return compact((await client.request("GET", "templates")).json())


@server.tool()
@safe_tool
async def list_projects() -> str:
    """Получить проекты студента."""
    async with BlaBlaTexClient() as client:
        return compact((await client.request("GET", "projects")).json())


@server.tool()
@safe_tool
async def create_project(
    template: str, fields: dict[str, str | int | float | bool | None], title: str
) -> str:
    """Создать проект по шаблону, указав поля и название."""
    async with BlaBlaTexClient() as client:
        response = await client.request(
            "POST", "projects", json={"template_slug": template, "fields": fields, "title": title}
        )
        return compact(response.json())


@server.tool()
@safe_tool
async def get_template_guide(project_id: str) -> str:
    """Получить руководство шаблона для проекта."""
    async with BlaBlaTexClient() as client:
        return compact(
            (await client.request("GET", f"{project_url(project_id)}/template-guide")).json()
        )


@server.tool()
@safe_tool
async def upload_materials(project_id: str, paths: list[str]) -> str:
    """Загрузить материалы из рабочей папки, не открывая скрытые и секретные файлы."""
    url = f"{project_url(project_id)}/upload"
    files = await asyncio.to_thread(load_materials, paths)
    async with BlaBlaTexClient() as client:
        response = await client.request("POST", url, data={"dir": "materials"}, files=files)
        return compact(response.json())


def file_url(project_id: str, path: str) -> str:
    """Проверить путь и закодировать его для передачи в URL."""
    validate_project_path(path)
    return f"{project_url(project_id)}/files/{quote(path, safe='/')}"


@server.tool()
@safe_tool
async def list_files(project_id: str) -> str:
    """Получить дерево файлов проекта."""
    async with BlaBlaTexClient() as client:
        return compact((await client.request("GET", f"{project_url(project_id)}/tree")).json())


@server.tool()
@safe_tool
async def read_file(
    project_id: str,
    path: str,
    start: int = 1,
    end: int | None = None,
    offset: int = 0,
    expected_etag: str | None = None,
) -> str:
    """Прочитать строки по LF; при продолжении передать next_offset и etag предыдущей страницы."""
    max_file_size = 2 * 1024 * 1024
    if (
        not 1 <= start <= max_file_size
        or (end is not None and not start <= end <= max_file_size)
        or not 0 <= offset <= max_file_size
    ):
        raise InputError("Неверный диапазон строк или смещение")
    if offset and not expected_etag:
        raise InputError("Для продолжения передайте etag предыдущей страницы")
    async with BlaBlaTexClient() as client:
        response = await client.request("GET", file_url(project_id, path))
    if not response.headers.get("content-type", "").startswith("text/plain"):
        raise InputError("Файл не является текстовым")
    etag = response.headers.get("etag")
    if etag is not None and len(etag) > 128:
        raise InputError("Сервер сообщил недопустимую версию файла")
    if expected_etag is not None and expected_etag != etag:
        raise InputError("Файл изменился; начните чтение заново")
    raw = response.text
    segments = raw.split("\n") if raw else []
    lines = [part + "\n" for part in segments[:-1]]
    if segments and segments[-1]:
        lines.append(segments[-1])
    text = "".join(lines[start - 1 : end])
    if offset > len(text):
        raise InputError("Смещение за пределами диапазона")
    low, high = 0, min(len(text) - offset, 4800)
    while low < high:
        size = (low + high + 1) // 2
        probe = json.dumps(text[offset : offset + size], ensure_ascii=False)
        if len(probe) <= 4200:
            low = size
        else:
            high = size - 1
    next_offset = offset + low if offset + low < len(text) else None
    if next_offset is not None and not etag:
        raise InputError("Сервер не сообщил версию файла; нельзя безопасно продолжить чтение")
    return json.dumps(
        {
            "path": path,
            "start": start,
            "end": end,
            "total_lines": len(lines),
            "etag": etag,
            "offset": offset,
            "next_offset": next_offset,
            "truncated": next_offset is not None,
            "content": text[offset : offset + low],
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


@server.tool()
@safe_tool
async def write_file(project_id: str, path: str, content: str) -> str:
    """Записать или создать текстовый файл проекта."""
    async with BlaBlaTexClient() as client:
        response = await client.request(
            "PUT",
            file_url(project_id, path),
            content=content.encode("utf-8"),
            headers={"Content-Type": "text/plain; charset=utf-8"},
        )
        return compact(response.json())


@server.tool()
@safe_tool
async def edit_file(project_id: str, path: str, old: str, new: str) -> str:
    """Заменить одно уникальное вхождение, сохранив параллельные правки."""
    if not old:
        raise InputError("Заменяемый текст не должен быть пустым")
    url = file_url(project_id, path)
    async with BlaBlaTexClient() as client:
        for attempt in range(2):
            current = await client.request("GET", url)
            if not current.headers.get("content-type", "").startswith("text/plain"):
                raise InputError("Файл не является текстовым")
            etag = current.headers.get("etag")
            if not etag:
                raise InputError("Сервер не сообщил версию файла")
            text = current.text
            first = text.find(old)
            if first < 0 or text.find(old, first + 1) >= 0:
                raise InputError("Текст не найден или встречается больше одного раза")
            try:
                response = await client.request(
                    "PUT",
                    url,
                    content=text.replace(old, new, 1).encode("utf-8"),
                    headers={"Content-Type": "text/plain; charset=utf-8", "If-Match": etag},
                )
                return compact(response.json())
            except APIError as error:
                if error.status != 412 or attempt != 0:
                    raise
    raise RuntimeError("Не удалось записать файл")


@server.tool(name="compile")
@safe_tool
async def compile_project(project_id: str) -> str:
    """Запустить сборку и дождаться результата до двух минут."""
    async with BlaBlaTexClient() as client:
        build_id: UUID | None = None
        try:
            async with asyncio.timeout(120):
                result = (await client.request("POST", f"{project_url(project_id)}/builds")).json()
                if result.get("status") not in {"queued", "running"}:
                    return compact(result)
                build_id = UUID(result["id"])
                while result.get("status") in {"queued", "running"}:
                    result = (
                        await client.request("GET", f"builds/{build_id}", params={"wait": 60})
                    ).json()
        except TimeoutError:
            if build_id is None:
                raise APIError("Не удалось подтвердить запуск сборки за две минуты") from None
            return compact(
                {"id": str(build_id), "status": "pending", "message": "Сборка ещё выполняется"}
            )
        return compact(result)


@server.tool()
@safe_tool
async def run_checks(project_id: str) -> str:
    """Запустить проверки отчёта, дождавшись до 60 секунд."""
    async with BlaBlaTexClient() as client:
        response = await client.request(
            "POST", f"{project_url(project_id)}/checks", params={"wait": 60}
        )
        return compact(response.json())


@server.tool()
@safe_tool
async def download_pdf(project_id: str, path: str | None = None, overwrite: bool = False) -> str:
    """Сохранить PDF последней успешной сборки внутри рабочей папки."""
    require_secure_files(write=True)
    project = project_url(project_id)
    destination = path
    if destination is not None:
        validate_project_path(destination)
    async with BlaBlaTexClient() as client:
        if destination is None:
            data = (await client.request("GET", project)).json()
            title = unicodedata.normalize("NFC", data["title"].casefold())
            slug = re.sub(r"[\W_]+", "-", title)[:60].strip("-")
            destination = f"reports/{slug or UUID(project_id)}.pdf"
        latest = (
            await client.request("GET", f"{project}/builds/latest", params={"status": "ok"})
        ).json()
        build_id = UUID(latest["id"])
        response = await client.request("GET", f"builds/{build_id}/pdf", max_bytes=50 * 1024 * 1024)
    if not response.headers.get("content-type", "").lower().startswith("application/pdf"):
        raise InputError("Сервер вернул не PDF")
    saved = await asyncio.to_thread(save_pdf, destination, response.content, overwrite)
    return compact({"path": saved, "build_id": str(build_id)})


def main() -> None:
    server.run(transport="stdio")
