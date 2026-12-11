"""Вход изолированного контейнера Word. Слушает только файловый Unix-сокет."""

import base64
import io
import json
import os
import re
import socket
import subprocess
from collections import Counter
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from socketserver import UnixStreamServer
from tempfile import TemporaryDirectory
from typing import BinaryIO
from xml.parsers.expat import ExpatError, ParserCreate
from zipfile import BadZipFile, ZipFile

from app.modules.materials.convert import Failure, check_archive

SOCKET_PATH = Path("/run/docx/converter.sock")
MAX_DOCX = 20 * 1024 * 1024
MAX_AST = 20 * 1024 * 1024
MAX_IMAGES = 100
MAX_ISSUES = 200
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_MEDIA = re.compile(r"(?:word/)?(media/[^/\\]+)\.(png|jpe?g)$", re.IGNORECASE)
_XML_PART = re.compile(r"word/(document|footnotes|endnotes|header\d+|footer\d+)\.xml")
_WORD_OMISSIONS = {
    "object": ("embedded_object", "Встроенные объекты Word требуют ручного переноса."),
    "pict": ("drawing", "Устаревший рисунок Word может требовать ручного переноса."),
    "altChunk": ("external_document", "Вложенный документ исключён."),
    "commentRangeStart": ("comment", "Комментарии Word не переносятся."),
    "ins": ("track_changes", "Исправления Word перенесены в принятом виде."),
    "del": ("track_changes", "Исправления Word перенесены в принятом виде."),
    "txbxContent": ("text_box", "Текст внутри фигуры требует сверки."),
}
_GRAPHIC_OMISSIONS = {
    "chart": ("chart", "Диаграмма Word требует ручного переноса."),
    "relIds": ("diagram", "Схема SmartArt требует ручного переноса."),
}


class TooLarge(Exception):
    """Перенос выходит за пределы памяти рабочего каталога."""


def issue(code: str, location: str, reason: str) -> dict[str, str]:
    return {"code": code, "location": location, "reason": reason}


def _audit_xml(part: BinaryIO, location: str) -> list[dict[str, str]]:
    """Учитывает элементы, которые читатель DOCX может опустить ещё до построения дерева."""
    counts: Counter[tuple[str, str]] = Counter()
    parser = ParserCreate(namespace_separator="|")

    def reject_doctype(*args: object) -> None:
        raise BadZipFile

    def start(tag: str, attrs: dict[str, str]) -> None:
        namespace, _, name = tag.rpartition("|")
        feature = _WORD_OMISSIONS.get(name) if namespace == W_NS else _GRAPHIC_OMISSIONS.get(name)
        if feature:
            counts[feature] += 1

    parser.StartDoctypeDeclHandler = reject_doctype
    parser.StartElementHandler = start
    while chunk := part.read(64 * 1024):
        parser.Parse(chunk, False)
    parser.Parse(b"", True)
    return [
        issue(code, location, f"{reason} Количество элементов: {count}.")
        for (code, reason), count in counts.items()
    ]


def _image_paths(blocks: list[object]) -> set[str]:
    paths: set[str] = set()
    pending: list[object] = list(blocks)
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            content = node.get("c")
            if node.get("t") == "Image" and isinstance(content, list) and len(content) == 3:
                target = content[2]
                if isinstance(target, list) and target and isinstance(target[0], str):
                    paths.add(target[0])
            pending.append(content)
        elif isinstance(node, list):
            pending.extend(node)
    return paths


def _read_images(
    archive: ZipFile, blocks: list[object], issues: list[dict[str, str]]
) -> dict[str, dict[str, str]]:
    images: dict[str, dict[str, str]] = {}
    total = 0
    for target in sorted(_image_paths(blocks)):
        match = _MEDIA.fullmatch(target)
        if match is None:
            continue
        member = f"word/{match[1]}.{match[2]}"
        try:
            item = archive.getinfo(member)
        except KeyError:
            continue
        if len(images) >= MAX_IMAGES or total + item.file_size > MAX_DOCX:
            issues.append(issue("image_limit", "Рисунки", "Превышен объём переноса изображений."))
            break
        data = archive.read(item)
        png = match[2].lower() == "png"
        signature = b"\x89PNG\r\n\x1a\n" if png else b"\xff\xd8\xff"
        if not data.startswith(signature):
            continue
        total += len(data)
        extension = "png" if png else "jpg"
        images[target] = {
            "name": f"image-{len(images) + 1}.{extension}",
            "mime": "image/png" if png else "image/jpeg",
            "data": base64.b64encode(data).decode("ascii"),
        }
    return images


def convert(data: bytes) -> dict[str, object]:
    check_archive(data, 200 * 1024 * 1024, 10_000)
    issues: list[dict[str, str]] = []
    with ZipFile(io.BytesIO(data)) as archive, TemporaryDirectory() as work:
        for part in archive.namelist():
            if match := _XML_PART.fullmatch(part):
                with archive.open(part) as opened:
                    issues.extend(_audit_xml(opened, match[1]))
                if match[1].startswith(("header", "footer")):
                    issues.append(issue("page_layout", match[1], "Колонтитулы задаёт шаблон ВКР."))
        root = Path(work)
        document = root / "input.docx"
        document.write_bytes(data)
        output = root / "output.json"
        subprocess.run(
            [
                "/usr/local/bin/pandoc",
                "--sandbox",
                "--from=docx",
                "--to=json",
                "--track-changes=accept",
                "--output",
                str(output),
                str(document),
            ],
            cwd=root,
            env={"HOME": work, "TMPDIR": work, "LANG": "C.UTF-8"},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
            # Оставляем время на ограниченную проверку XML и упаковку ответа.
            timeout=55,
        )
        if output.stat().st_size > MAX_AST:
            raise TooLarge
        blocks = json.loads(output.read_bytes())["blocks"]
        images = _read_images(archive, blocks, issues)
    dropped = len(issues) - MAX_ISSUES
    if dropped > 0:
        issues = issues[:MAX_ISSUES]
        issues.append(issue("report_limit", "Документ", f"Сокращено записей отчёта: {dropped}."))
    return {"blocks": blocks, "images": images, "issues": issues}


class Handler(BaseHTTPRequestHandler):
    """Внутренний протокол с одним активным запросом и без пользовательских логов."""

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        self.respond(200 if self.path == "/health" else 404)

    def do_POST(self) -> None:
        if self.path != "/convert":
            self.respond(404)
            return
        length = self.headers.get("Content-Length", "")
        if not length.isascii() or not length.isdecimal() or len(length) > 10:
            self.respond(422)
            return
        size = int(length)
        if not 0 < size <= MAX_DOCX:
            self.respond(413)
            return
        try:
            data = self.rfile.read(size)
            if len(data) != size:
                self.respond(422)
                return
            self.respond(200, convert(data))
        except (BadZipFile, ExpatError, ValueError, subprocess.CalledProcessError, RuntimeError):
            self.respond(422)
        except (TooLarge, Failure):
            self.respond(413)
        except subprocess.TimeoutExpired:
            self.respond(504)
        except OSError:
            self.respond(503)

    def respond(self, status: int, value: dict[str, object] | None = None) -> None:
        body = json.dumps(value, ensure_ascii=False).encode() if value is not None else b""
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)


class Server(UnixStreamServer):
    def get_request(self) -> tuple[socket.socket, str]:
        connection, address = super().get_request()
        connection.settimeout(8)
        return connection, address


def main() -> None:
    SOCKET_PATH.unlink(missing_ok=True)
    os.umask(0o077)
    with Server(str(SOCKET_PATH), Handler) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
