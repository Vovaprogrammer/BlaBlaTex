"""Проверка запуска entry point настоящим MCP-клиентом."""

from mcp import Client, StdioServerParameters


async def test_stdio_server_starts_and_lists_tools() -> None:
    params = StdioServerParameters(command="blablatex-mcp")
    async with Client(params) as client:
        result = await client.list_tools()
        assert {tool.name for tool in result.tools} >= {
            "get_profile",
            "list_templates",
            "list_projects",
            "create_project",
            "get_template_guide",
        }
