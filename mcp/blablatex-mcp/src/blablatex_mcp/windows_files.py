"""Локальные файлы на Windows. Загрузка модуля только на Windows."""

from __future__ import annotations

import msvcrt
import os
import secrets
import stat
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

import ntsecuritycon
import pywintypes
import win32api
import win32con as con
import win32file as files
import win32security as security

from blablatex_mcp.local_files import InputError


@contextmanager
def _parents(root: Path, relative: Path, *, create: bool) -> Iterator[Path]:
    """Держать каталоги без разрешения на их замену до конца операции."""
    if len(root.drive) != 2 or files.GetDriveType(root.anchor) != con.DRIVE_FIXED:
        raise InputError("Нужна рабочая папка на локальном диске")
    for part in relative.parts:
        if part.endswith((" ", ".")) or ":" in part or "~" in part or Path(part).is_reserved():
            raise InputError("Недопустимый путь файла")
    try:
        if win32api.GetVolumeInformation(root.anchor)[4] != "NTFS":
            raise InputError("Нужна рабочая папка на NTFS")
        with ExitStack() as stack:
            current = Path(root.anchor)
            # Удерживаем и предков рабочей папки, иначе её можно перенаправить.
            for part in (*root.parts[1:], *relative.parts[:-1]):
                inside = current.is_relative_to(root)
                current = current / part
                if inside and create:
                    try:
                        current.mkdir()
                    except FileExistsError:
                        pass
                share = con.FILE_SHARE_READ
                if create and current == (root / relative).parent:
                    # При переименовании Windows открывает каталог назначения для
                    # записи. FILE_SHARE_DELETE по-прежнему запрещён.
                    share |= con.FILE_SHARE_WRITE
                handle = files.CreateFile(
                    str(current),
                    ntsecuritycon.FILE_LIST_DIRECTORY | ntsecuritycon.FILE_READ_ATTRIBUTES,
                    share,
                    None,
                    con.OPEN_EXISTING,
                    con.FILE_FLAG_BACKUP_SEMANTICS | files.FILE_FLAG_OPEN_REPARSE_POINT,
                    None,
                )
                stack.callback(handle.Close)
                attrs = files.GetFileInformationByHandle(handle)[0]
                if (
                    not attrs & con.FILE_ATTRIBUTE_DIRECTORY
                    or attrs & con.FILE_ATTRIBUTE_REPARSE_POINT
                ):
                    raise PermissionError("Недопустимая папка")
                if inside and attrs & con.FILE_ATTRIBUTE_HIDDEN:
                    raise InputError("Скрытые папки запрещены")
            yield current / relative.name
    except pywintypes.error as exc:
        raise OSError(0, "Ошибка доступа к файлу", None, exc.winerror) from exc


def open_material(root: Path, relative: Path) -> int:
    """Передать Python проверенный дескриптор, не открывая файл по имени повторно."""
    with _parents(root, relative, create=False) as path:
        handle = files.CreateFile(
            str(path),
            con.GENERIC_READ,
            con.FILE_SHARE_READ,
            None,
            con.OPEN_EXISTING,
            files.FILE_FLAG_OPEN_REPARSE_POINT,
            None,
        )
        info = files.GetFileInformationByHandle(handle)
        if (
            info[0] & (con.FILE_ATTRIBUTE_REPARSE_POINT | con.FILE_ATTRIBUTE_HIDDEN)
            or info[7] != 1
            or files.GetFileType(handle) != files.FILE_TYPE_DISK
        ):
            raise InputError("Нужен обычный файл без ссылок")
        fd = msvcrt.open_osfhandle(int(handle), os.O_RDONLY | os.O_BINARY)
        handle.Detach()
        return fd


def _private_attributes() -> pywintypes.SECURITY_ATTRIBUTES:
    """Ограничить доступ к временному и итоговому PDF текущим пользователем."""
    token = security.OpenProcessToken(win32api.GetCurrentProcess(), con.TOKEN_QUERY)
    user, _ = security.GetTokenInformation(token, security.TokenUser)
    sid = security.ConvertSidToStringSid(user)
    attributes = security.SECURITY_ATTRIBUTES()
    attributes.SECURITY_DESCRIPTOR = security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f"O:{sid}D:P(A;;FA;;;{sid})", security.SDDL_REVISION_1
    )
    return attributes


def save_pdf(relative: Path, content: bytes, overwrite: bool) -> None:
    """Создать и переименовать PDF по открытому дескриптору в том же каталоге."""
    with _parents(Path.cwd(), relative, create=True) as target:
        try:
            attrs = target.lstat().st_file_attributes
        except FileNotFoundError:
            pass
        else:
            if attrs & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_DIRECTORY):
                raise PermissionError("Недопустимый путь PDF")
        # Рабочая папка может быть задана коротким именем 8.3, а дескриптор
        # возвращает длинный путь. Нормализуем уже проверенный каталог.
        directory = Path(win32api.GetLongPathName(str(target.parent)))
        tmp = directory / f".blablatex-{secrets.token_hex(16)}.tmp"
        handle = files.CreateFile(
            str(tmp),
            con.GENERIC_WRITE | con.DELETE,
            0,
            _private_attributes(),
            con.CREATE_NEW,
            con.FILE_ATTRIBUTE_NORMAL,
            None,
        )
        try:
            # Сверяем реальный путь открытого файла до передачи ему содержимого.
            actual = files.GetFinalPathNameByHandle(handle, 0)
            if Path(actual.removeprefix("\\\\?\\")) != tmp:
                raise PermissionError("Недопустимый путь PDF")
            _, written = files.WriteFile(handle, content)
            if written != len(content):
                raise OSError("Неполная запись PDF")
            try:
                files.SetFileInformationByHandle(
                    handle,
                    files.FileRenameInfo,
                    {"ReplaceIfExists": overwrite, "RootDirectory": None, "FileName": str(target)},
                )
            except pywintypes.error as exc:
                if exc.winerror in (80, 183):
                    raise FileExistsError from exc
                raise
        except BaseException:
            files.SetFileInformationByHandle(handle, files.FileDispositionInfo, True)
            raise
        finally:
            handle.Close()
