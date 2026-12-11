"""Подготовка двух деревьев LaTeX и сборка PDF с цветовым выделением."""

import asyncio
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import IO

from app.archive import MB, pack_result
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
_TOKEN = re.compile(
    r"%[^\n]*"
    r"|\\verb\*?(?P<delimiter>[^\sA-Za-z])[^\n]*?(?P=delimiter)"
    r"|\\begin\s*\{(?P<verbatim>verbatim\*?|Verbatim|lstlisting)\}"
    r"|\\(?P<include>input|include)(?![A-Za-z@])"
    r"(?:\s*\{(?P<braced>[^{}\n]+)\}|[ \t]+(?P<bare>[\w./-]+))?"
    r"|\\[^A-Za-z\n]"
)


class SourceError(ValueError):
    """Невозможно раскрыть исходники в пределах снимка."""


def _literal_path(path: str) -> bool:
    # Те же ограничения на относительное имя, что у точки входа.
    return len(path) <= 255 and is_valid_main(f"{path}.tex")


def _source_path(root: Path, name: str) -> Path:
    if not _literal_path(name):
        raise SourceError("Недопустимый путь подключаемого исходника")
    path = root / name
    if not path.is_file() and not name.endswith(".tex"):
        path = root / f"{name}.tex"
    if not path.is_file():
        raise SourceError("Подключаемого исходника нет в снимке")
    return path


def _expand(root: Path, main: str, target: IO[str], deadline: float) -> None:
    remaining = _MAX_EXPANDED_BYTES

    def write(text: str) -> None:
        nonlocal remaining
        if time.monotonic() >= deadline:
            raise TimeoutError
        remaining -= len(text.encode())
        if remaining < 0:
            raise SourceError("Развёрнутый исходник слишком большой")
        target.write(text)

    def visit(path: Path, parents: tuple[Path, ...]) -> None:
        if path in parents or len(parents) >= _MAX_DEPTH:
            raise SourceError("Цикл или слишком глубокое подключение исходника")
        if time.monotonic() >= deadline:
            raise TimeoutError
        if path.stat().st_size > _MAX_EXPANDED_BYTES:
            raise SourceError("Подключаемый исходник слишком большой")
        source = path.read_text(encoding="utf-8")
        cursor = 0
        scan = 0
        while token := _TOKEN.search(source, scan):
            scan = token.end()
            if (environment := token["verbatim"]) is not None:
                ending = f"\\end{{{environment}}}"
                end = source.find(ending, scan)
                scan = end + len(ending) if end >= 0 else len(source)
            if (include := token["include"]) is None:
                continue
            name = token["braced"] or token["bare"]
            if name is None:
                raise SourceError("Подключаемый исходник должен иметь буквальный путь")
            write(source[cursor : token.start()])
            separator = "\n\\clearpage\n" if include == "include" else "\n"
            write(separator)
            visit(_source_path(root, name.strip()), (*parents, path))
            write(separator)
            cursor = scan
        write(source[cursor:])

    visit(root / main, ())


def _restore_graphics(old_text: Path, before: Path, after: Path, deadline: float) -> None:
    """Целевые рисунки имеют приоритет. Возвращаем пропавшие пути старых рисунков."""
    source = old_text.read_text(encoding="utf-8")
    paths = {match[1].strip() for match in _GRAPHIC.finditer(source)}
    for path in sorted(paths):
        if time.monotonic() >= deadline:
            raise TimeoutError
        if not _literal_path(path):
            continue
        suffixes = ("",) if Path(path).suffix else _GRAPHIC_SUFFIXES
        candidates = [f"{path}{suffix}" for suffix in suffixes]
        if any((after / candidate).exists() for candidate in candidates):
            continue
        asset = next((name for name in candidates if (before / name).is_file()), None)
        if asset is not None:
            destination = after / asset
            destination.parent.mkdir(parents=True, exist_ok=True)
            (before / asset).rename(destination)


def _prepare(job: Path, before: Path, after: Path, mains: tuple[str, str], deadline: float) -> None:
    old_text = job / "before.tex"
    with old_text.open("w", encoding="utf-8") as output:
        _expand(before, mains[0], output, deadline)
    with (job / "after.tex").open("w", encoding="utf-8") as output:
        _expand(after, mains[1], output, deadline)
    _restore_graphics(old_text, before, after, deadline)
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
    except TimeoutError:
        result = RunResult("timeout", None, 0)
    except (OSError, UnicodeError, SourceError) as error:
        await asyncio.to_thread(log.write_text, str(error), "utf-8")
        result = RunResult("error", None, 0)

    files = {"output.log": log}
    if pdf is not None:
        files["output.pdf"] = pdf
    if not log.exists():
        await asyncio.to_thread(log.touch)
    details = {
        "status": result.status,
        "stage": None if result.status == "ok" else stage,
        "exit_code": result.exit_code,
        "duration_ms": round((time.monotonic() - started) * 1000),
    }
    return await asyncio.to_thread(pack_result, details, files)
