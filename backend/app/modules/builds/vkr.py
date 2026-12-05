"""Входы сборок ВКР и имена их PDF."""

from collections.abc import Iterable

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.events import BuildDocument
from app.core.storage import Storage
from app.modules.projects import scans
from app.modules.projects.models import File, Project
from app.modules.projects.paths import DEFENSE_PATHS, HANDOUT_PATH, SLIDES_PATH, SPEECH_PATH
from app.modules.projects.schemas import Engine, ProjectKind
from app.modules.projects.vkr_schemas import ScanMime, ScanSlot
from app.modules.templates.naming import safe_filename

FRONT_MATTER = "vkr/frontmatter.tex"
OPTIONS = "_bbt/vkr/options.tex"
OPTIONS_MARKER = "BBT-VKR-ELECTRONIC"
_SCAN_DIR = "_bbt/vkr"
_DEFENSE_MAIN = {"slides": SLIDES_PATH, "handout": HANDOUT_PATH}
_PDF_PREFIX = {"electronic": "Электронная копия", "slides": "Презентация", "handout": "Раздатка"}
_MACROS: dict[ScanSlot, str] = {
    "title": "bbtVkrScanTitle",
    "assignment": "bbtVkrScanAssignment",
    "supervisor_review": "bbtVkrScanSupervisorReview",
    "review": "bbtVkrScanReview",
}
_EXTENSIONS: dict[ScanMime, str] = {
    "application/pdf": "pdf",
    "image/png": "png",
    "image/jpeg": "jpg",
}


class ElectronicBuildError(ValueError):
    """Ошибка входов электронной копии с сообщением для студента."""


def build_files(files: Iterable[File], kind: ProjectKind, document: BuildDocument) -> list[File]:
    """Записка и материалы к защите используют одни файлы проекта и свои точки входа."""
    if kind != "vkr":
        return list(files)
    if document in ("main", "electronic"):
        return [file for file in files if file.path not in DEFENSE_PATHS]
    excluded = {SPEECH_PATH, HANDOUT_PATH if document == "slides" else SLIDES_PATH}
    return [file for file in files if file.path not in excluded]


def main_file(project: Project, document: BuildDocument) -> str:
    return _DEFENSE_MAIN.get(document, project.main_file)


def engine_for_document(project: Project, document: BuildDocument) -> Engine:
    return "xelatex" if document in _DEFENSE_MAIN else project.engine


def pdf_name(name: str, document: BuildDocument) -> str:
    label = _PDF_PREFIX.get(document)
    return name if label is None else safe_filename(f"{label}_{name}")


async def electronic_files(
    session: AsyncSession, storage: Storage, project: Project, files: list[File]
) -> tuple[list[tuple[str, bytes]], list[bytes]]:
    if not any(file.path == FRONT_MATTER and file.kind == "text" for file in files):
        raise ElectronicBuildError("Шаблон записки не поддерживает электронную копию со сканами.")
    if any(
        file.path in {"_bbt", _SCAN_DIR} or file.path.startswith(f"{_SCAN_DIR}/") for file in files
    ):
        raise ElectronicBuildError("Папка _bbt/vkr зарезервирована для сборки со сканами.")
    try:
        sources = await scans.read_build_scans(session, storage, project)
    except AppError as error:
        raise ElectronicBuildError("Подписанный скан не найден. Загрузите его ещё раз.") from error

    extra: list[tuple[str, bytes]] = []
    options = [rf"\typeout{{{OPTIONS_MARKER}}}" + "\n"]
    markers = [OPTIONS_MARKER.encode()]
    for scan in sources:
        path = f"{_SCAN_DIR}/{scan.slot}.{_EXTENSIONS[scan.mime]}"
        extra.append((path, scan.content))
        include = (
            "bbtVkrIncludePdfScan" if scan.mime == "application/pdf" else "bbtVkrIncludeImageScan"
        )
        marker = f"BBT-VKR-SCAN-{scan.slot}"
        # Отметка подтверждает в логе, что шаблон раскрыл макрос этой позиции.
        markers.append(marker.encode())
        options.append(
            rf"\def\{_MACROS[scan.slot]}{{\typeout{{{marker}}}\{include}{{{path}}}}}" + "\n"
        )
    extra.append((OPTIONS, "".join(options).encode()))
    return extra, markers
