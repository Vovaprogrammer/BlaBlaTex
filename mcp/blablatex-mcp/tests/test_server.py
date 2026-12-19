"""Проверка запуска entry point настоящим MCP-клиентом."""

import sys
from importlib.metadata import entry_points

from mcp import Client, StdioServerParameters


async def test_stdio_server_starts_and_lists_tools() -> None:
    assert any(
        point.value == "blablatex_mcp.server:main"
        for point in entry_points(group="console_scripts", name="blablatex-mcp")
    )
    params = StdioServerParameters(
        command=sys.executable, args=["-c", "from blablatex_mcp.server import main; main()"]
    )
    async with Client(params) as client:
        result = await client.list_tools()
        assert {tool.name for tool in result.tools} >= {
            "get_profile",
            "list_templates",
            "list_projects",
            "create_project",
            "get_template_guide",
            "upload_materials",
            "list_files",
            "read_file",
            "read_result",
            "write_file",
            "edit_file",
            "compile",
            "run_checks",
            "download_pdf",
        }
