"""Проверка запуска entry point настоящим MCP-клиентом."""

import re
import sys
from importlib.metadata import entry_points
from pathlib import Path

from mcp import Client, StdioServerParameters


def download_pdf_examples() -> list[set[str]]:
    architecture = Path(__file__).resolve().parents[3] / "docs" / "architecture.md"
    examples = re.findall(r"`download_pdf\(([^)]*)\)`", architecture.read_text(encoding="utf-8"))
    return [{name.strip() for name in example.split(",")} for example in examples]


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

    schema = next(tool.input_schema for tool in result.tools if tool.name == "download_pdf")
    examples = download_pdf_examples()
    for arguments in examples:
        assert arguments <= schema["properties"].keys()
        assert set(schema["required"]) <= arguments
    assert any("path" in arguments for arguments in examples)
