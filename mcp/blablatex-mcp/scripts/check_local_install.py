"""Проверить MCP через stdio на локальном BlaBlaTex и сохранить тестовый PDF."""

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import CallToolResult, TextContent


def response_text(result: CallToolResult) -> str:
    return "\n".join(item.text for item in result.content if isinstance(item, TextContent))


async def call(session: ClientSession, name: str, **arguments: object) -> str:
    result = await session.call_tool(name, arguments)
    text = response_text(result)
    if result.is_error:
        raise RuntimeError(f"{name}: {text}")
    return text


async def check(workdir: Path, url: str, token: str, command: str) -> None:
    exercise = workdir / "zadanie.txt"
    exercise.write_text(
        "Цель работы — проверить сложение двух целых чисел.\nЗадание — сложить 20 и 22.\n",
        encoding="utf-8",
    )
    source = workdir / "sum.py"
    source.write_text("print(20 + 22)\n", encoding="utf-8")
    measured = (
        await asyncio.to_thread(subprocess.check_output, [sys.executable, str(source)], text=True)
    ).strip()
    output = workdir / "result.txt"
    output.write_text(measured + "\n", encoding="utf-8")
    server = StdioServerParameters(
        command=command,
        cwd=workdir,
        env={"BLABLATEX_URL": url, "BLABLATEX_TOKEN": token},
    )

    async with stdio_client(server) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            await call(session, "get_profile")
            assert "mtuci-lab" in await call(session, "list_templates")
            project = json.loads(
                await call(
                    session,
                    "create_project",
                    template="mtuci-lab",
                    title="Проверка MCP",
                    fields={
                        "discipline": "Информатика",
                        "lab_number": 1,
                        "lab_title": "Сложение целых чисел",
                        "variant": "1",
                        "teacher": "Проверяющий",
                    },
                )
            )
            project_id = project["id"]
            assert project_id in await call(session, "list_projects")
            assert "sections/goal.tex" in await call(
                session, "get_template_guide", project_id=project_id
            )
            filenames = [exercise.name, source.name, output.name]
            material_paths = {f"materials/{name}" for name in filenames}
            uploaded = json.loads(
                await call(session, "upload_materials", project_id=project_id, paths=filenames)
            )
            assert {item["path"] for item in uploaded["items"]} == material_paths
            workspace_files = json.loads(await call(session, "list_files", project_id=project_id))
            assert material_paths <= {item["path"] for item in workspace_files["items"]}
            sections = {
                "goal": "Проверить сложение двух целых чисел.",
                "task": r"\begin{bbttask}\item сложить 20 и 22.\label{task:sum}\end{bbttask}",
                "progress": (
                    r"\subsection{Сложение (пункт~\ref{task:sum})}"
                    "\nКод приведён в листинге~\\ref{lst:sum}.\n"
                    r"\bbtCodeFile[Python]{materials/sum.py}{Сложение чисел}{lst:sum}"
                    f"\nРезультат программы — {measured}."
                ),
                "conclusion": f"При сложении чисел 20 и 22 получено {measured}.",
            }
            for section, text in sections.items():
                path = f"sections/{section}.tex"
                page = json.loads(
                    await call(session, "read_file", project_id=project_id, path=path)
                )
                await call(
                    session,
                    "write_file",
                    project_id=project_id,
                    path=path,
                    content=page["content"].splitlines()[0] + "\n" + text + "\n",
                )
            result = json.loads(await call(session, "compile", project_id=project_id))
            if result["status"] != "ok":
                raise RuntimeError(f"Сборка завершилась со статусом {result['status']}: {result}")
            checks = json.loads(await call(session, "run_checks", project_id=project_id))
            if not checks["pdf_checked"] or checks["errors_count"]:
                raise RuntimeError(f"Проверки PDF: {checks}")
            saved = json.loads(await call(session, "download_pdf", project_id=project_id))
            assert saved["path"] == "reports/проверка-mcp.pdf"
            pdf = workdir / saved["path"]
            assert saved["build_id"] == result["id"] == checks["build_id"]
            assert pdf.read_bytes().startswith(b"%PDF-")
            text = await asyncio.to_thread(
                subprocess.check_output, ["pdftotext", str(pdf), "-"], text=True
            )
            assert all(
                section in text for section in ("Цель работы", "Задание", "Ход работы", "Выводы")
            )
            assert f"получено {measured}" in text
            sys.stdout.write(
                f"MCP: 3 материала, 4 раздела, сборка {result['status']}, PDF проверен\n"
            )
            sys.stdout.write(
                f"Ошибок: {checks['errors_count']}, предупреждений: {checks['warnings_count']}\n"
            )
            sys.stdout.write(f"PDF: {pdf} ({pdf.stat().st_size} байт)\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workdir", type=Path, help="Новая папка для входных файлов и PDF")
    parser.add_argument("--command", default="blablatex-mcp", help="Команда запуска stdio-сервера")
    args = parser.parse_args()
    url = os.environ.get("BLABLATEX_URL", "http://localhost:8765")
    if urlsplit(url).hostname not in ("localhost", "127.0.0.1", "::1"):
        parser.error("Проверка предназначена для локальной установки BlaBlaTex")
    token = os.environ.get("BLABLATEX_TOKEN")
    if not token:
        parser.error("Передайте токен тестового аккаунта через BLABLATEX_TOKEN")
    if not shutil.which(args.command) or not shutil.which("pdftotext"):
        parser.error("Нужны blablatex-mcp и pdftotext")
    workdir = args.workdir.resolve()
    workdir.mkdir()
    asyncio.run(check(workdir, url, token, args.command))


if __name__ == "__main__":
    main()
