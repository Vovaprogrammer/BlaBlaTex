"""Безопасное чтение локальных материалов относительно рабочей папки."""

import importlib
import mimetypes
import os
import secrets
import stat
import sys
import unicodedata
from pathlib import Path


class InputError(ValueError):
    """Безопасное сообщение об ошибке аргументов инструмента."""


TEXT_EXTENSIONS = frozenset(
    ".tex .bib .sty .cls .txt .md .csv .json .jsonl .log .yaml .yml .xml "
    ".py .java .c .cpp .h .js .ts .sql .go .rs .kt .cs .asm".split()
)
BINARY_EXTENSIONS = frozenset(".png .jpg .jpeg .svg .pdf .docx .pptx .xlsx .ipynb".split())


def require_secure_files(*, write: bool = False) -> None:
    """Отказать, если ОС не обеспечивает нужные операции без перехода по ссылкам."""
    if sys.platform == "win32":
        try:
            importlib.import_module("blablatex_mcp.windows_files")
        except ImportError:
            raise InputError("Безопасная работа с локальными файлами требует pywin32") from None
        return
    required = ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK")
    functions = (os.open, os.mkdir, os.link, os.unlink, os.rename) if write else (os.open,)
    if (
        any(not hasattr(os, name) for name in required)
        or any(function not in os.supports_dir_fd for function in functions)
        or (write and os.link not in os.supports_follow_symlinks)
    ):
        raise InputError(
            "Безопасная работа с локальными файлами недоступна на этой платформе; "
            "загрузка и сохранение PDF отключены"
        )


def validate_project_path(path: str) -> None:
    """Проверить правила имён проекта из архитектуры 9.8."""
    if len(path) > 255 or unicodedata.normalize("NFC", path) != path:
        raise InputError("Недопустимый путь файла")
    for part in path.split("/"):
        if (
            not part
            or part.startswith(".")
            or part.lower() == "latexmkrc"
            or len(part) > 100
            or len(part.encode("utf-8")) > 255
            or any(
                c in '\\:%#~$&^{}\x60"' or unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
                for c in part
            )
        ):
            raise InputError("Недопустимый путь файла")


def save_pdf(path: str, content: bytes, overwrite: bool) -> str:
    """Атомарно сохранить PDF внутри рабочей папки без перехода по симлинкам."""
    require_secure_files(write=True)
    validate_project_path(path)
    if not path.lower().endswith(".pdf"):
        raise InputError("Имя файла должно оканчиваться на .pdf")
    if sys.platform == "win32":
        from blablatex_mcp import windows_files

        windows_files.save_pdf(Path(path), content, overwrite)
        return path
    parts = path.split("/")
    fd = os.open(Path.cwd(), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    tmp = None
    try:
        for part in parts[:-1]:
            try:
                os.mkdir(part, dir_fd=fd)
            except FileExistsError:
                pass
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        candidate = f".blablatex-{secrets.token_hex(16)}.tmp"
        file_fd = os.open(
            candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd
        )
        tmp = candidate
        with os.fdopen(file_fd, "wb") as file:
            file.write(content)
        if overwrite:
            os.replace(tmp, parts[-1], src_dir_fd=fd, dst_dir_fd=fd)
        else:
            os.link(tmp, parts[-1], src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            os.unlink(tmp, dir_fd=fd)
        tmp = None
        return path
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp, dir_fd=fd)
            except FileNotFoundError:
                pass
        os.close(fd)


def _open_material(root: Path, relative: Path) -> int:
    if sys.platform == "win32":
        from blablatex_mcp import windows_files

        return windows_files.open_material(root, relative)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in relative.parts[:-1]:
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    finally:
        os.close(fd)


def load_materials(paths: list[str]) -> list[tuple[str, tuple[str, bytes, str]]]:
    """Проверить все файлы до загрузки; чтение без перехода по новым симлинкам."""
    require_secure_files()
    if not 1 <= len(paths) <= 100:
        raise InputError("Нужно от 1 до 100 файлов")
    root = Path.cwd() if sys.platform == "win32" else Path.cwd().resolve(strict=True)
    result: list[tuple[str, tuple[str, bytes, str]]] = []
    total = 0
    names: set[str] = set()
    for supplied in paths:
        expanded = Path(supplied).expanduser()
        if ".." in expanded.parts or any(
            p.startswith(".") and p not in (".", "..") for p in expanded.parts
        ):
            raise InputError("Скрытые файлы и переходы за пределы папки запрещены")
        if sys.platform == "win32":
            if expanded.anchor and not expanded.is_absolute():
                raise InputError("Недопустимый путь файла")
            resolved = root / expanded
        else:
            resolved = expanded.resolve(strict=True)
        try:
            relative = resolved.relative_to(root)
        except ValueError:
            raise InputError("Разрешены только файлы внутри рабочей папки") from None
        if not relative.parts or any(p.startswith(".") for p in relative.parts):
            raise InputError("Скрытые файлы запрещены")
        name = resolved.name
        validate_project_path(f"materials/{name}")
        suffix = resolved.suffix.lower()
        if suffix not in TEXT_EXTENSIONS | BINARY_EXTENSIONS or suffix in {".key", ".pem"}:
            raise InputError("Тип файла не разрешён")
        if name in names:
            raise InputError("Имена загружаемых файлов должны различаться")
        names.add(name)
        file_fd = _open_material(root, relative)
        with os.fdopen(file_fd, "rb") as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise InputError("Можно загружать только обычные файлы")
            limit = 2 * 1024 * 1024 if suffix in TEXT_EXTENSIONS else 20 * 1024 * 1024
            if info.st_size > limit:
                raise InputError("Превышен лимит размера файла")
            content = file.read(limit + 1)
            if len(content) > limit:
                raise InputError("Превышен лимит размера файла")
        total += len(content)
        if total > 200 * 1024 * 1024:
            raise InputError("Превышен лимит размера запроса")
        result.append(
            ("files", (name, content, mimetypes.guess_type(name)[0] or "application/octet-stream"))
        )
    return result
