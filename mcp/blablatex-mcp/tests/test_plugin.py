"""Локальные проверки структуры плагина без запуска сервера или сети."""

import ast
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PLUGIN = ROOT / "mcp" / "claude-plugin"
PACKAGE = ROOT / "mcp" / "blablatex-mcp" / "src" / "blablatex_mcp"


def test_plugin_configuration() -> None:
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    config = json.loads((PLUGIN / ".mcp.json").read_text(encoding="utf-8"))
    options = manifest["userConfig"]
    assert manifest["name"] == "blablatex"
    assert options["api_token"]["sensitive"] is True
    assert all(options[key]["required"] for key in ("api_token", "server_url"))
    server = config["mcpServers"]["blablatex"]
    assert server["type"] == "stdio"
    assert server["command"] == "uvx"
    assert server["args"] == [
        "--from",
        "git+https://github.com/Vovaprogrammer/BlaBlaTex@develop#subdirectory=mcp/blablatex-mcp",
        "blablatex-mcp",
    ]
    assert server["env"] == {
        "BLABLATEX_URL": "${user_config.server_url}",
        "BLABLATEX_TOKEN": "${user_config.api_token}",
    }


def test_marketplace_points_to_plugin() -> None:
    marketplace = json.loads(
        (ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8")
    )
    entry = marketplace["plugins"][0]
    assert marketplace["owner"]["name"]
    assert entry == {"name": "blablatex", "source": "./mcp/claude-plugin"}
    assert (ROOT / entry["source"] / ".claude-plugin" / "plugin.json").is_file()


def test_skill_and_server_instructions_stay_in_sync() -> None:
    skill = (PLUGIN / "skills" / "lab-report" / "SKILL.md").read_bytes()
    assert skill == (PACKAGE / "lab-report.md").read_bytes()
    text = skill.decode("utf-8").replace("\r\n", "\n")
    assert text.startswith("---\nname: lab-report\ndescription:")
    assert "Дождись явного согласия до написания разделов" in text
    calls = [
        "create_project",
        "upload_materials",
        "план отчёта",
        "`compile`",
        "`run_checks`",
        "`download_pdf`",
    ]
    positions = [text.index(call) for call in calls]
    assert positions == sorted(positions)
    assert "get_template_guide" in text
    assert "Не выдумывай" in text
    assert "После любой правки с момента последней успешной сборки повтори `compile`" in text
    assert "только PDF последней успешной сборки актуальных файлов" in text
    assert "Если сборка или проверка не удалась" in text

    tree = ast.parse((PACKAGE / "server.py").read_text(encoding="utf-8"))
    assignments = [
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "instructions" for target in node.targets
        )
    ]
    assert len(assignments) == 1
    assert ast.unparse(assignments[0].value) == (
        "files('blablatex_mcp').joinpath('lab-report.md').read_text(encoding='utf-8')"
    )
    calls_to_server = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "MCPServer"
    ]
    assert len(calls_to_server) == 1
    assert any(
        keyword.arg == "instructions"
        and isinstance(keyword.value, ast.Name)
        and keyword.value.id == "instructions"
        for keyword in calls_to_server[0].keywords
    )
