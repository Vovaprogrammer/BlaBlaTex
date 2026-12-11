"""Подготовка двух деревьев LaTeX и сборка PDF с цветовым выделением."""

import asyncio
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import IO

from app.archive import MB, DeadlineExceeded, check_deadline, pack_result
from app.runner import (
    MAX_OUTPUT_FILE_BYTES,
    OUT_DIR,
    RunResult,
    is_valid_main,
    run_command,
    run_latexmk,
)

_MAX_DEPTH = 32
_MAX_EXPANDED_BYTES = 16 * MB
_MAX_PDF_BYTES = 50 * MB
_GRAPHIC_SUFFIXES = (".pdf", ".png", ".jpg", ".jpeg")
_GRAPHIC = re.compile(r"\\includegraphics\*?\s*(?:\[[^\]]*\]\s*)?\{([^{}\n]+)\}")
_GRAPHIC_PATHS = re.compile(r"\\graphicspath\s*\{((?:\s*\{[^{}\n]+\}\s*)+)\}")
_GROUP_TOKEN = re.compile(r"\\[^A-Za-z\n]|%[^\n]*|[{}]")
_END_OF_LINE = re.compile(r"[ \t]*(?:%[^\n]*)?\n")
_TOKEN = re.compile(
    r"%[^\n]*"
    r"|\\verb\*?(?P<delimiter>[^\sA-Za-z])[^\n]*?(?P=delimiter)"
    r"|\\begin\s*\{(?P<verbatim>verbatim\*?|Verbatim|lstlisting)\}"
    r"|\\includeonly\s*\{(?P<include_only>[^{}]*)\}"
    r"|\\(?P<file_guard>IfFileExists|InputIfFileExists)(?![A-Za-z@])"
    r"|\\(?P<include>input|include)(?![A-Za-z@])"
    r"(?:\s*\{(?P<braced>[^{}\n]+)\}|[ \t]+(?P<bare>[\w./-]+))?"
    r"|\\[^A-Za-z\n]"
)


class SourceError(ValueError):
    """Невозможно раскрыть исходники в пределах снимка."""


def _literal_path(path: str) -> bool:
    # Те же ограничения на относительное имя, что у точки входа.
    return len(path) <= 255 and is_valid_main(f"{path}.tex")


def _source_path(root: Path, name: str) -> Path | None:
    if not _literal_path(name):
        raise SourceError("Недопустимый путь подключаемого исходника")
    path = root / name
    if not path.is_file() and not name.endswith(".tex"):
        path = root / f"{name}.tex"
    return path if path.is_file() else None


def _arguments(source: str, offset: int) -> tuple[list[str], int] | None:
    """Читает три аргумента проверки файла, включая вложенные группы."""
    arguments = []
    for _ in range(3):
        while offset < len(source) and source[offset].isspace():
            offset += 1
        if offset == len(source) or source[offset] != "{":
            return None
        depth = 1
        for token in _GROUP_TOKEN.finditer(source, offset + 1):
            if token[0] == "{":
                depth += 1
            elif token[0] == "}":
                depth -= 1
            if depth == 0:
                arguments.append(source[offset + 1 : token.start()])
                offset = token.end()
                break
        else:
            return None
    return arguments, offset


def _expand(root: Path, main: str, target: IO[str], deadline: float) -> None:
    remaining = _MAX_EXPANDED_BYTES
    include_only: set[str] | None = None
    last_char = "\n"

    def write(text: str) -> None:
        nonlocal remaining, last_char
        check_deadline(deadline)
        remaining -= len(text.encode())
        if remaining < 0:
            raise SourceError("Развёрнутый исходник слишком большой")
        target.write(text)
        if text:
            last_char = text[-1]

    def visit(path: Path, parents: tuple[Path, ...]) -> None:
        if path in parents or len(parents) >= _MAX_DEPTH:
            raise SourceError("Цикл или слишком глубокое подключение исходника")
        check_deadline(deadline)
        if path.stat().st_size > _MAX_EXPANDED_BYTES:
            raise SourceError("Подключаемый исходник слишком большой")
        process(path.read_text(encoding="utf-8"), (*parents, path))

    def process(source: str, parents: tuple[Path, ...], conditional_depth: int = 0) -> None:
        nonlocal include_only
        if len(parents) + conditional_depth > _MAX_DEPTH:
            raise SourceError("Слишком глубокое условное подключение исходника")
        cursor = 0
        scan = 0
        while token := _TOKEN.search(source, scan):
            check_deadline(deadline)
            scan = token.end()
            if (environment := token["verbatim"]) is not None:
                ending = f"\\end{{{environment}}}"
                end = source.find(ending, scan)
                scan = end + len(ending) if end >= 0 else len(source)
            if (only := token["include_only"]) is not None:
                include_only = {name.strip() for name in only.split(",")}
            if (guard := token["file_guard"]) is not None:
                parsed = _arguments(source, scan)
                if parsed is None:
                    continue
                (name, present, absent), scan = parsed
                name = name.strip()
                # Условие может обращаться к системному ресурсу. Его проверит сам TeX.
                if not _literal_path(name) or not name.endswith(".tex"):
                    continue
                path = _source_path(root, name)
                if guard == "InputIfFileExists" and path is None and (present or absent):
                    # Сохраняем обработчик TeX, если выбор ветки зависит от окружения.
                    continue
                write(source[cursor : token.start()])
                process(present if path is not None else absent, parents, conditional_depth + 1)
                if guard == "InputIfFileExists" and path is not None:
                    visit(path, parents)
                cursor = scan
                continue
            if (include := token["include"]) is None:
                continue
            name = token["braced"] or token["bare"]
            if name is None:
                continue
            name = name.strip()
            excluded = (
                include == "include" and include_only is not None and name not in include_only
            )
            path = None if excluded else _source_path(root, name)
            if path is None and not excluded:
                # Условно подключаемый внешний файл остаётся под контролем TeX.
                continue
            write(source[cursor : token.start()])
            if include == "include":
                write("\n\\clearpage\n")
            if path is not None:
                visit(path, parents)
            if include == "include":
                write("\n\\clearpage\n")
            if end_of_line := _END_OF_LINE.match(source, scan):
                scan = end_of_line.end()
            if last_char != "\n":
                write("\n")
            cursor = scan
        write(source[cursor:])

    visit(root / main, ())


def _graphics_dirs(source: str) -> list[Path]:
    directories = [Path()]
    for match in _GRAPHIC_PATHS.finditer(source):
        for directory in re.findall(r"\{([^{}]+)\}", match[1]):
            name = directory.strip().rstrip("/")
            if _literal_path(name):
                directories.append(Path(name))
    return directories


def _restore_graphics(
    old_text: Path, new_text: Path, before: Path, after: Path, deadline: float
) -> None:
    """Целевые рисунки имеют приоритет. Возвращаем пропавшие пути старых рисунков."""
    source = old_text.read_text(encoding="utf-8")
    old_dirs = _graphics_dirs(source)
    new_dirs = _graphics_dirs(new_text.read_text(encoding="utf-8"))
    paths = {match[1].strip() for match in _GRAPHIC.finditer(source)}
    for path in sorted(paths):
        check_deadline(deadline)
        if not _literal_path(path):
            continue
        suffix = Path(path).suffix
        if suffix and suffix.lower() not in _GRAPHIC_SUFFIXES:
            continue
        suffixes = ("",) if suffix else _GRAPHIC_SUFFIXES
        candidates = [f"{path}{suffix}" for suffix in suffixes]
        if any(
            (after / directory / name).is_file() for name in candidates for directory in new_dirs
        ):
            continue
        asset = next(
            (
                (before / directory / name, name)
                for name in candidates
                for directory in old_dirs
                if (before / directory / name).is_file()
            ),
            None,
        )
        if asset is not None:
            source_file, name = asset
            destination = after / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source_file, destination)


def _prepare(job: Path, before: Path, after: Path, mains: tuple[str, str], deadline: float) -> None:
    old_text = job / "before.tex"
    new_text = job / "after.tex"
    with old_text.open("w", encoding="utf-8") as output:
        _expand(before, mains[0], output, deadline)
    with new_text.open("w", encoding="utf-8") as output:
        _expand(after, mains[1], output, deadline)
    _restore_graphics(old_text, new_text, before, after, deadline)
    shutil.rmtree(before)


async def build_diff(
    job: Path,
    before: Path,
    after: Path,
    mains: tuple[str, str],
    timeout_s: int,
    started: float,
) -> bytes:
    deadline = started + timeout_s
    log = job / "latexdiff.log"
    stage = "latexdiff"
    pdf: Path | None = None
    try:
        await asyncio.to_thread(_prepare, job, before, after, mains, deadline)
        with tempfile.NamedTemporaryFile(
            dir=after, prefix="bbt-diff-", suffix=".tex", delete=False
        ) as file:
            diff = Path(file.name)
        command = [
            "prlimit",
            f"--fsize={MAX_OUTPUT_FILE_BYTES}",
            "--",
            "latexdiff",
            "--encoding=utf8",
            "--type=CFONT",
            "--graphics-markup=both",
            "before.tex",
            "after.tex",
        ]
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError
        result = await run_command(command, job, diff, left, errors=log)
        if result.status == "ok":
            stage = "xelatex"
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError
            log = job / "latexmk.txt"
            result = await run_latexmk(after, log, "xelatex", diff.name, left)
            out = after / OUT_DIR
            tex_log = out / f"{diff.stem}.log"
            if tex_log.is_file() and not tex_log.is_symlink():
                log = tex_log
            candidate = out / f"{diff.stem}.pdf"
            if result.status == "ok":
                if (
                    candidate.is_file()
                    and not candidate.is_symlink()
                    and candidate.stat().st_size <= _MAX_PDF_BYTES
                ):
                    pdf = candidate
                else:
                    result = RunResult("error", result.exit_code, result.duration_ms)
    except (DeadlineExceeded, TimeoutError):
        result = RunResult("timeout", None, 0)
    except (OSError, UnicodeError, SourceError) as error:
        await asyncio.to_thread(log.write_text, str(error), "utf-8")
        result = RunResult("error", None, 0)

    return await asyncio.to_thread(pack_diff, result, stage, started, log, pdf)


def pack_diff(
    result: RunResult, stage: str, started: float, log: Path, pdf: Path | None = None
) -> bytes:
    files = {"output.log": log}
    if pdf is not None:
        files["output.pdf"] = pdf
    if not log.exists():
        log.touch()
    details = {
        "status": result.status,
        "stage": None if result.status == "ok" else stage,
        "exit_code": result.exit_code,
        "duration_ms": round((time.monotonic() - started) * 1000),
    }
    return pack_result(details, files)
