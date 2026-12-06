"""Инструменты MCP-сервера со стандартным транспортом stdio."""

import asyncio
import json
from uuid import UUID

from mcp.server import MCPServer

from blablatex_mcp.client import BlaBlaTexClient
from blablatex_mcp.local_files import load_materials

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


def main() -> None:
    server.run(transport="stdio")
