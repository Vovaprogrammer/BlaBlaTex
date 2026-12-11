"""Безопасная распаковка проекта и упаковка результата сборки (architecture.md 9.7, 9.8)."""

import errno
import gzip
import io
import json
import tarfile
import time
import zlib
from pathlib import Path
from typing import IO

MB = 1024 * 1024
MAX_ARCHIVE_BYTES = 200 * MB
MAX_UNPACKED_BYTES = 200 * MB
MAX_FILES = 10_000


class ArchiveError(Exception):
    """Архив битый или небезопасный. Сообщение — для бэкенда, на русском."""


class ArchiveTooLargeError(Exception):
    """Архив больше лимитов 9.8."""


class DeadlineExceeded(Exception):
    """Истёк бюджет подготовки. tarfile заворачивает OSError в ошибку формата."""


def is_safe_relative_path(path: str) -> bool:
    """Относительный путь через «/» без «.», «..», пустых сегментов, «\\» и управляющих символов."""
    if not path or path.startswith("/") or "\\" in path:
        return False
    if any(ord(char) < 32 or ord(char) == 127 for char in path):
        return False
    return all(segment not in ("", ".", "..") for segment in path.split("/"))


def check_deadline(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise DeadlineExceeded


class _TimedArchive:
    """Проверяет бюджет между чтениями сжатого архива."""

    def __init__(self, file: IO[bytes], deadline: float) -> None:
        self.file = file
        self.deadline = deadline

    def read(self, size: int = -1) -> bytes:
        check_deadline(self.deadline)
        return self.file.read(size)

    def seek(self, offset: int, whence: int = 0) -> int:
        check_deadline(self.deadline)
        return self.file.seek(offset, whence)

    def tell(self) -> int:
        return self.file.tell()


def extract_project(archive: IO[bytes], dest: Path, *, deadline: float | None = None) -> None:
    """Распаковывает tar.gz в dest: только обычные файлы и папки, в пределах лимитов.

    Ссылки отклоняются целиком: symlink на /etc/passwd внутри проекта TeX прочитал бы
    как обычный файл, и openin_any его бы не остановил.
    """

    def checked_filter(member: tarfile.TarInfo, path: str) -> tarfile.TarInfo | None:
        check_deadline(deadline)
        return tarfile.data_filter(member, path)

    try:
        source = archive if deadline is None else _TimedArchive(archive, deadline)
        with tarfile.open(fileobj=source, mode="r:gz") as tar:
            members = _checked_members(tar, deadline)
            dest.mkdir(parents=True)
            # Фильтр data — вторая линия защиты: сбрасывает setuid и права владельца.
            tar.extractall(dest, members=members, filter=checked_filter)
            check_deadline(deadline)
    except (tarfile.TarError, EOFError, zlib.error, gzip.BadGzipFile) as error:
        raise ArchiveError("Архив повреждён или это не tar.gz") from error
    except OSError as error:
        # Кончилось место в tmpfs — архив тут ни при чём, пусть будет внутренняя ошибка.
        if error.errno == errno.ENOSPC:
            raise
        # Например, в архиве и файл sections, и файл sections/intro.tex.
        raise ArchiveError("Архив не распаковать: в нём конфликтуют пути") from error


def _checked_members(tar: tarfile.TarFile, deadline: float | None) -> list[tarfile.TarInfo]:
    members: list[tarfile.TarInfo] = []
    unpacked = 0
    for member in tar:
        check_deadline(deadline)
        if not (member.isfile() or member.isdir()):
            raise ArchiveError(f"В архиве ссылка или особый файл: {member.name}")
        if not is_safe_relative_path(member.name):
            raise ArchiveError(f"Недопустимый путь в архиве: {member.name}")
        members.append(member)
        unpacked += member.size
        if len(members) > MAX_FILES:
            raise ArchiveTooLargeError(f"В архиве больше {MAX_FILES} файлов")
        if unpacked > MAX_UNPACKED_BYTES:
            raise ArchiveTooLargeError(
                f"Проект в распакованном виде больше {MAX_UNPACKED_BYTES // MB} МБ"
            )
    return members


def pack_result(result: dict[str, str | int | None], files: dict[str, Path]) -> bytes:
    """tar.gz ответа: result.json и те файлы из files, которые существуют."""
    buffer = io.BytesIO()
    # PDF уже сжат — сильнее сжимать нет смысла, только трата процессора.
    with tarfile.open(fileobj=buffer, mode="w:gz", compresslevel=1) as tar:
        data = json.dumps(result).encode()
        info = tarfile.TarInfo("result.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
        for name, path in files.items():
            if path.is_file():
                tar.add(path, arcname=name, recursive=False)
    return buffer.getvalue()
