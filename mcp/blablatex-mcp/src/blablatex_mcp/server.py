"""Инструменты MCP-сервера со стандартным транспортом stdio."""

import asyncio
import json
from urllib.parse import quote
from uuid import UUID

from mcp.server import MCPServer

from blablatex_mcp.client import APIError, BlaBlaTexClient
from blablatex_mcp.local_files import load_materials, save_pdf, validate_project_path

server = MCPServer("BlaBlaTex", version="0.1.0")


def compact(value: object) -> str:
    """Ограничить размер выдачи, явно обозначая усечение."""
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if len(text) > 5000:
        return text[:4960] + "… [ответ сокращён]"
    return text


def project_url(project_id: str) -> str:
    """Не позволять подменять адрес REST произвольным путём."""
    return f"projects/{UUID(project_id)}"


@server.tool()
async def get_profile() -> str:
    """Получить профиль студента."""
    async with BlaBlaTexClient() as client:
        return compact((await client.request("GET", "profile")).json())


@server.tool()
async def list_templates() -> str:
    """Получить список доступных шаблонов."""
    async with BlaBlaTexClient() as client:
        return compact((await client.request("GET", "templates")).json())


@server.tool()
async def list_projects() -> str:
    """Получить проекты студента."""
    async with BlaBlaTexClient() as client:
        return compact((await client.request("GET", "projects")).json())


@server.tool()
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
async def get_template_guide(project_id: str) -> str:
    """Получить руководство шаблона для проекта."""
    async with BlaBlaTexClient() as client:
        return compact(
            (await client.request("GET", f"{project_url(project_id)}/template-guide")).json()
        )


@server.tool()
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
async def list_files(project_id: str) -> str:
    """Получить дерево файлов проекта."""
    async with BlaBlaTexClient() as client:
        return compact((await client.request("GET", f"{project_url(project_id)}/tree")).json())


@server.tool()
async def read_file(project_id: str, path: str, start: int = 1, end: int | None = None) -> str:
    """Прочитать диапазон строк текстового файла; строки нумеруются с единицы."""
    if start < 1 or (end is not None and end < start):
        raise ValueError("Неверный диапазон строк")
    async with BlaBlaTexClient() as client:
        response = await client.request("GET", file_url(project_id, path))
    if not response.headers.get("content-type", "").startswith("text/plain"):
        raise ValueError("Файл не является текстовым")
    lines = response.text.splitlines(keepends=True)
    text = "".join(lines[start - 1 : end])
    return compact({"path": path, "start": start, "total_lines": len(lines), "content": text})


@server.tool()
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
async def edit_file(project_id: str, path: str, old: str, new: str) -> str:
    """Заменить одно уникальное вхождение, сохранив параллельные правки."""
    if not old:
        raise ValueError("Заменяемый текст не должен быть пустым")
    url = file_url(project_id, path)
    async with BlaBlaTexClient() as client:
        for attempt in range(2):
            current = await client.request("GET", url)
            if not current.headers.get("content-type", "").startswith("text/plain"):
                raise ValueError("Файл не является текстовым")
            etag = current.headers.get("etag")
            if not etag:
                raise ValueError("Сервер не сообщил версию файла")
            text = current.text
            first = text.find(old)
            if first < 0 or text.find(old, first + 1) >= 0:
                raise ValueError("Текст не найден или встречается больше одного раза")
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
async def compile_project(project_id: str) -> str:
    """Запустить сборку и дождаться результата до двух минут."""
    async with BlaBlaTexClient() as client:
        result = (await client.request("POST", f"{project_url(project_id)}/builds")).json()
        if result.get("status") not in {"queued", "running"}:
            return compact(result)
        build_id = UUID(result["id"])
        try:
            async with asyncio.timeout(120):
                while result.get("status") in {"queued", "running"}:
                    result = (
                        await client.request("GET", f"builds/{build_id}", params={"wait": 60})
                    ).json()
        except TimeoutError:
            return compact(
                {"id": str(build_id), "status": "pending", "message": "Сборка ещё выполняется"}
            )
        return compact(result)


@server.tool()
async def run_checks(project_id: str) -> str:
    """Запустить проверки отчёта, дождавшись до 60 секунд."""
    async with BlaBlaTexClient() as client:
        response = await client.request(
            "POST", f"{project_url(project_id)}/checks", params={"wait": 60}
        )
        return compact(response.json())


@server.tool()
async def download_pdf(project_id: str, path: str | None = None, overwrite: bool = False) -> str:
    """Сохранить PDF последней успешной сборки внутри рабочей папки."""
    project = project_url(project_id)
    destination = path if path is not None else f"reports/{UUID(project_id)}.pdf"
    validate_project_path(destination)
    async with BlaBlaTexClient() as client:
        latest = (
            await client.request("GET", f"{project}/builds/latest", params={"status": "ok"})
        ).json()
        build_id = UUID(latest["id"])
        response = await client.request("GET", f"builds/{build_id}/pdf", max_bytes=50 * 1024 * 1024)
    if not response.headers.get("content-type", "").lower().startswith("application/pdf"):
        raise ValueError("Сервер вернул не PDF")
    saved = await asyncio.to_thread(save_pdf, destination, response.content, overwrite)
    return compact({"path": saved, "build_id": str(build_id)})


def main() -> None:
    server.run(transport="stdio")
