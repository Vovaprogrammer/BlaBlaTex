"""Точка входа MCP-сервера со стандартным транспортом stdio."""

from mcp.server import MCPServer

server = MCPServer("BlaBlaTex", version="0.1.0")


def main() -> None:
    server.run(transport="stdio")
