"""ProjectTools в памяти для тестов агента (architecture.md 9.4): без БД, Redis и воркера.

Фейк ведёт себя как сервис файлов: пути проверяет validate_path, типы файлов и лимиты —
те же, что в 9.8, файлы role=generated (meta.tex) и папки с ними не меняются (9.6),
а агент (actor="ai", по умолчанию) материалы только читает.
Нумерацию строк, замену и поиск он берёт из projects/tools.py, как и настоящая реализация.
Что фейк ведёт себя как настоящая ProjectTools, проверяют общие тесты
tests/project_tools_contract.py.

    tools = FakeProjectTools(
        {"main.tex": MAIN},
        generated={"meta.tex": META},
        builds=[build_error(latex_error("Undefined control sequence", line=3)), build_ok()],
    )

run_checks проверяет файлы фейка тем же движком, что настоящая ProjectTools: шаблон — из
guide, какие проверки — checks, лог сборки для проверок по PDF — build_logs по build_id.
Сборку из сценария он берёт, только если файлы менялись после прошлой сборки.
"""

import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Literal

from app.core.errors import AppError
from app.modules.builds.schemas import BuildError
from app.modules.checks.context import BuildOutcome, MaterialSource, SectionSpec, Snapshot
from app.modules.checks.engine import check_project
from app.modules.checks.schemas import CHECK_IDS, PDF_CHECKS, CheckId, CheckResult
from app.modules.profiles.schemas import ProfileOut
from app.modules.projects import service as projects_service
from app.modules.projects.paths import (
    BINARY_FILE_TYPES,
    TEXT_FILE_EXTENSIONS,
    InvalidPathError,
    is_material_path,
    is_text_file_type,
    validate_path,
)
from app.modules.projects.schemas import FileInfo, FileKind, FileRole, ProjectKind
from app.modules.projects.service import (
    FILE_NOT_FOUND_MESSAGE,
    GENERATED_FILE_MESSAGE,
    PATH_NOT_FOUND_MESSAGE,
    TEXT_MIME,
    role_for,
)
from app.modules.projects.tools import (
    DEFAULT_MATERIAL_LIMIT,
    DEFAULT_MAX_RESULTS,
    Actor,
    BuildResult,
    EditResult,
    FileText,
    GuideField,
    ImageData,
    MaterialInfo,
    MaterialStatus,
    MaterialText,
    SearchHit,
    TemplateGuide,
    TemplateMacro,
    ToolError,
    ToolErrorCode,
    check_image,
    material_not_found,
    material_not_ready,
    material_slice,
    not_text_file,
    read_lines,
    replace_once,
    search_texts,
)
from app.modules.templates.schemas import TemplateSection
from app.modules.vkr_outline.index import SourceFile, index_outline, is_outline_source
from app.modules.vkr_outline.schemas import VkrOutline, VkrSearchOut
from app.modules.vkr_outline.search import search_outline

MATERIALS_DIR = "materials/"
MATERIALS_ONLY_READ_MESSAGE = "Материалы меняет только студент, ИИ их только читает"

# Шаблон и профиль по умолчанию: вымышленная лабораторная и вымышленный студент.
DEFAULT_GUIDE = TemplateGuide(
    slug="test-lab",
    title="Лабораторная работа",
    discipline="Структуры и алгоритмы обработки данных",
    main_file="main.tex",
    sections=[
        TemplateSection(
            id="goal",
            title="Цель работы",
            file="sections/goal.tex",
            required=True,
            guide="1–2 предложения из методички.",
        ),
        TemplateSection(
            id="progress",
            title="Ход работы",
            file="sections/progress.tex",
            required=True,
            guide="По заданиям: что сделано, код, скриншот результата.",
        ),
    ],
    ai_rules="Факты — только из материалов.",
    fields=[GuideField(key="lab_number", label="Номер работы", value=1, macro="\\bbtLabNumber")],
    macros=[
        TemplateMacro(
            usage="\\bbtScreenshot[width]{path}{caption}{label}",
            description="Рисунок «Рисунок N — caption»",
        )
    ],
)
DEFAULT_PROFILE = ProfileOut(
    last_name="Иванов",
    first_name="Иван",
    middle_name="Иванович",
    group_name="БВТ0000",
    faculty="Информационные технологии",
    department="Математическая кибернетика",
    updated_at=datetime(2026, 9, 1, tzinfo=UTC),
)


def latex_error(
    message: str, *, file: str | None = "main.tex", line: int | None = 1, context: str = ""
) -> BuildError:
    """Ошибка LaTeX для сценария сборки."""
    return BuildError(file=file, line=line, message=message, context=context, severity="error")


def build_ok(pages: int = 1) -> BuildResult:
    return BuildResult(status="ok", build_id=uuid.uuid4(), pages=pages, errors=[], warnings_count=0)


def build_error(*errors: BuildError, status: Literal["error", "timeout"] = "error") -> BuildResult:
    """Неудачная сборка; errors — ошибки и предупреждения, как в BuildResult."""
    return BuildResult(
        status=status,
        build_id=uuid.uuid4(),
        pages=None,
        errors=list(errors),
        warnings_count=sum(error.severity == "warning" for error in errors),
    )


# Сценарий сборки: итоги по очереди (последний повторяется) или функция от фейка —
# например, ошибка, пока в main.tex нет \end{document}.
type CompileScenario = Sequence[BuildResult] | Callable[[FakeProjectTools], BuildResult]


@dataclass(frozen=True)
class FakeMaterial:
    """Файл в materials/ и итог извлечения его текста (B2.7). Текст в content — код."""

    content: str | bytes
    text: str = ""
    status: MaterialStatus = "ready"
    description: str | None = None


@dataclass
class _Entry:
    kind: FileKind
    role: FileRole
    version: int
    updated_at: datetime
    size: int = 0
    text: str | None = None
    data: bytes | None = None
    mime: str | None = None


class FakeProjectTools:
    """Проект в памяти. Тест задаёт файлы, материалы и сценарий сборки, а потом смотрит
    содержимое (content) и вызванные действия (calls). locked = True — проект занят
    другим прогоном: изменения отвечают project_locked. Текстовые файлы из files
    в materials/ — материалы, текст которых ещё не извлечён (pending). actor — кто
    действует, как в ToolContext."""

    def __init__(
        self,
        files: Mapping[str, str] | None = None,
        *,
        generated: Mapping[str, str] | None = None,
        binary: Mapping[str, bytes] | None = None,
        materials: Mapping[str, FakeMaterial] | None = None,
        builds: CompileScenario = (),
        guide: TemplateGuide | None = None,
        main_file: str | None = None,
        profile: ProfileOut | None = None,
        actor: Actor = "ai",
        kind: ProjectKind = "lab",
        checks: Collection[CheckId] = CHECK_IDS,
        build_logs: Mapping[uuid.UUID, bytes] | None = None,
    ) -> None:
        self.calls: list[str] = []
        self.locked = False
        self.actor = actor
        self._kind = kind
        self._entries: dict[str, _Entry] = {}
        self._materials: dict[str, FakeMaterial] = {}
        self._last_version = 0
        self._builds = builds
        # Свой счётчик, а не calls: тест может очистить calls между шагами.
        self._compiles = 0
        self._guide = guide or DEFAULT_GUIDE
        self._main_file = main_file or self._guide.main_file
        self._profile = profile or DEFAULT_PROFILE
        self._checks = set(checks)
        self._build_logs = dict(build_logs or {})
        # Сколько раз менялись файлы и при каком счёте была последняя сборка: run_checks
        # берёт её же, пока файлы не менялись, — как сборку из кэша (раздел 6).
        self._revision = 0
        self._last_build: tuple[int, BuildResult] | None = None
        for path, text in (files or {}).items():
            path = _valid(path)
            self._add_text(path, text, role_for(path))
            # Текст материала ещё не извлечён — как после записи через сервис файлов.
            self._mark_pending(path, self._entries[path], text)
        for path, text in (generated or {}).items():
            self._add_text(path, text, "generated")
        for path, data in (binary or {}).items():
            self._add_binary(path, data, "source")
        for path, material in (materials or {}).items():
            if not path.startswith(MATERIALS_DIR):
                raise ValueError(f"Материал {path} должен лежать в {MATERIALS_DIR}")
            if isinstance(material.content, str):
                self._add_text(path, material.content, "material")
            else:
                self._add_binary(path, material.content, "material")
            self._materials[validate_path(path)] = material

    def content(self, path: str) -> str:
        """Текст файла как есть — для проверок в тестах."""
        text = self._entries[validate_path(path)].text
        if text is None:
            raise KeyError(path)
        return text

    async def list_files(self) -> list[FileInfo]:
        self.calls.append("list_files")
        return [_info(path, entry) for path, entry in sorted(self._entries.items())]

    async def read_file(
        self, path: str, start_line: int | None = None, end_line: int | None = None
    ) -> FileText:
        self.calls.append("read_file")
        path = _valid(path)
        entry, text = self._text(path)
        return read_lines(path, entry.version, text, start_line, end_line)

    async def search(self, query: str, max_results: int = DEFAULT_MAX_RESULTS) -> list[SearchHit]:
        return await self.search_filtered(query, max_results, None)

    async def search_filtered(
        self, query: str, max_results: int, include: Callable[[SearchHit], bool] | None
    ) -> list[SearchHit]:
        self.calls.append("search")
        texts = [
            (path, entry.text) for path, entry in self._entries.items() if entry.text is not None
        ]
        return search_texts(texts, query, max_results, include=include)

    def _outline_sources(self) -> dict[str, SourceFile]:
        if self._kind != "vkr":
            raise ToolError(
                ToolErrorCode.VALIDATION_ERROR, "Карта доступна только для проекта ВКР."
            )
        return {
            path: SourceFile(entry.text, entry.version)
            for path, entry in self._entries.items()
            if entry.role == "source"
            and entry.text is not None
            and is_outline_source(path, self._main_file)
        }

    async def get_vkr_outline(self) -> VkrOutline:
        self.calls.append("get_vkr_outline")
        return index_outline(self._main_file, self._outline_sources())

    async def search_vkr_sources(
        self,
        query: str,
        max_results: int = DEFAULT_MAX_RESULTS,
        *,
        section_id: str | None = None,
        source_revision: str | None = None,
    ) -> VkrSearchOut:
        self.calls.append("search_vkr_sources")
        try:
            return search_outline(
                self._main_file,
                self._outline_sources(),
                query,
                max_results,
                section_id=section_id,
                source_revision=source_revision,
            )
        except AppError as error:
            raise ToolError(ToolErrorCode(error.code.value), error.message, error.details) from None

    async def write_file(self, path: str, content: str) -> FileInfo:
        """Порядок проверок — как у записи файла в сервисе (write_text_file)."""
        self.calls.append("write_file")
        path = _valid(path)
        self._check_not_material(path)
        size = _check_text(content)
        self._check_unlocked()
        entry = self._entries.get(path)
        # Картинку или документ дальше отсечёт проверка типа — unsupported_file_type.
        if entry is not None and entry.kind == "folder":
            raise ToolError(ToolErrorCode.ALREADY_EXISTS, "По этому пути уже есть папка")
        if entry is not None and entry.role == "generated":
            raise _generated_file()
        _check_text_type(path)
        self._check_project_size(size - (entry.size if entry else 0))
        if entry is None:
            entry = self._add(path, _Entry("text", role_for(path), 0, _now(), mime=TEXT_MIME))
        self._set_text(entry, content, size)
        self._mark_pending(path, entry, content)
        return _info(path, entry)

    async def edit_file(self, path: str, old: str, new: str) -> EditResult:
        self.calls.append("edit_file")
        path = _valid(path)
        self._check_not_material(path)
        self._check_unlocked()
        entry, text = self._text(path)
        if entry.role == "generated":
            raise _generated_file()
        content, line = replace_once(text, old, new)
        size = _check_text(content)
        self._check_project_size(size - entry.size)
        self._set_text(entry, content, size)
        self._mark_pending(path, entry, content)
        return EditResult(file=_info(path, entry), line=line)

    async def delete_file(self, path: str) -> None:
        self.calls.append("delete_file")
        path = _valid(path)
        self._check_not_material(path)
        self._check_unlocked()
        entry = self._entries.get(path)
        if entry is None:
            raise ToolError(ToolErrorCode.NOT_FOUND, PATH_NOT_FOUND_MESSAGE)
        if entry.role == "generated":
            raise _generated_file()
        inside = sorted(other for other in self._entries if other.startswith(f"{path}/"))
        for other in inside:
            if self._entries[other].role == "generated":
                raise ToolError(
                    ToolErrorCode.FORBIDDEN,
                    f"В папке есть файл {other}, он создаётся автоматически",
                )
        for removed in [path, *inside]:
            del self._entries[removed]
            self._materials.pop(removed, None)
        self._revision += 1

    async def compile(self) -> BuildResult:
        self.calls.append("compile")
        return self._next_build()

    def _next_build(self) -> BuildResult:
        self._compiles += 1
        if callable(self._builds):
            result = self._builds(self)
        elif not self._builds:
            result = build_ok()
        else:
            result = self._builds[min(self._compiles, len(self._builds)) - 1]
        self._last_build = (self._revision, result)
        return result

    async def list_materials(self) -> list[MaterialInfo]:
        self.calls.append("list_materials")
        return [
            MaterialInfo(
                path=path,
                mime=self._entries[path].mime,
                size=self._entries[path].size,
                status=material.status,
                description=material.description,
            )
            for path, material in sorted(self._materials.items())
        ]

    async def read_material(
        self, path: str, offset: int = 0, limit: int = DEFAULT_MATERIAL_LIMIT
    ) -> MaterialText:
        self.calls.append("read_material")
        material = self._materials.get(_valid(path))
        if material is None:
            raise material_not_found()
        if material.status != "ready":
            raise material_not_ready(material.status)
        return material_slice(material.text, offset, limit)

    async def get_image(self, path: str) -> ImageData:
        self.calls.append("get_image")
        path = _valid(path)
        entry = self._entries.get(path)
        if entry is None or entry.kind == "folder":
            raise ToolError(ToolErrorCode.NOT_FOUND, FILE_NOT_FOUND_MESSAGE)
        check_image(path)
        # .png и .jpg текстом не сохранить, поэтому у картинки всегда есть байты.
        assert entry.data is not None and entry.mime is not None
        return ImageData(data=entry.data, mime=entry.mime)

    # Копии: правка результата в одном тесте не должна менять данные по умолчанию в других.
    async def get_template_guide(self) -> TemplateGuide:
        self.calls.append("get_template_guide")
        return self._guide.model_copy(deep=True)

    async def get_profile(self) -> ProfileOut:
        self.calls.append("get_profile")
        return self._profile.model_copy(deep=True)

    async def run_checks(self) -> CheckResult:
        return self._run_checks(require_sections=False)

    async def run_report_checks(self) -> CheckResult:
        """Финальные проверки прогона с обязательными разделами."""
        return self._run_checks(require_sections=True)

    def _run_checks(self, *, require_sections: bool) -> CheckResult:
        self.calls.append("run_checks")
        checks = self._checks | {"section-empty"} if require_sections else self._checks
        outcome = None
        build_id = None
        if checks & PDF_CHECKS:
            if self._last_build is not None and self._last_build[0] == self._revision:
                result = self._last_build[1]
            else:
                result = self._next_build()
            build_id = result.build_id
            errors = sum(error.severity == "error" for error in result.errors)
            outcome = BuildOutcome(result.status, errors, self._build_logs.get(build_id))
        findings = check_project(self._snapshot(), checks, outcome)
        errors_count = sum(finding.level == "error" for finding in findings)
        return CheckResult(
            findings=findings,
            errors_count=errors_count,
            warnings_count=len(findings) - errors_count,
            build_id=build_id,
            pdf_checked=True,
        )

    def _snapshot(self) -> Snapshot:
        guide = self._guide
        profile = self._profile
        materials = tuple(
            MaterialSource(
                path=path,
                status=material.status,
                text=material.text if material.status == "ready" else None,
                description=material.description,
            )
            for path, material in sorted(self._materials.items())
        )
        values = [field.value for field in guide.fields] + [
            profile.last_name,
            profile.first_name,
            profile.middle_name,
            profile.group_name,
            profile.faculty,
            profile.department,
        ]
        return Snapshot(
            main_file=self._main_file,
            sections=tuple(
                SectionSpec(section.title, section.file, section.required)
                for section in guide.sections
            ),
            texts={path: e.text for path, e in self._entries.items() if e.text is not None},
            files=frozenset(path for path, e in self._entries.items() if e.kind != "folder"),
            materials=materials,
            values=tuple(str(value) for value in values if value is not None),
            field_keys=frozenset(field.key for field in guide.fields),
        )

    def _check_not_material(self, path: str) -> None:
        """Агент материалы только читает (9.4)."""
        if self.actor == "ai" and (path == MATERIALS_DIR.rstrip("/") or is_material_path(path)):
            raise ToolError(ToolErrorCode.FORBIDDEN, MATERIALS_ONLY_READ_MESSAGE)

    def _check_unlocked(self) -> None:
        if self.locked:
            raise ToolError(ToolErrorCode.PROJECT_LOCKED, "Проект занят: идёт другой прогон")

    def _text(self, path: str) -> tuple[_Entry, str]:
        """Текстовый файл. Нет его или это папка — not_found, не текст — unsupported_file_type."""
        entry = self._entries.get(path)
        if entry is None or entry.kind == "folder":
            raise ToolError(ToolErrorCode.NOT_FOUND, FILE_NOT_FOUND_MESSAGE)
        if entry.text is None:
            raise not_text_file(path)
        return entry, entry.text

    def _check_project_size(self, added: int) -> None:
        used = sum(entry.size for entry in self._entries.values())
        # Лимит читается из сервиса при каждом вызове: тест может его подменить.
        limit = projects_service.PROJECT_MAX_BYTES
        if used + added > limit:
            raise ToolError(
                ToolErrorCode.PAYLOAD_TOO_LARGE,
                f"Проект не может быть больше {limit // (1024 * 1024)} МБ. Удалите ненужные файлы.",
            )

    def _mark_pending(self, path: str, entry: _Entry, content: str) -> None:
        """Новый или изменённый материал: текст ещё не извлечён — как material_text (раздел 5)."""
        if entry.role == "material":
            self._materials[path] = FakeMaterial(content, status="pending")

    def _set_text(self, entry: _Entry, content: str, size: int) -> None:
        self._last_version += 1
        self._revision += 1
        entry.text, entry.size = content, size
        entry.version, entry.updated_at = self._last_version, _now()

    def _add(self, path: str, entry: _Entry) -> _Entry:
        """Кладёт новый файл, создав папки над ним. На месте папки файл — already_exists."""
        parents = _parents(path)
        for parent in parents:
            existing = self._entries.get(parent)
            if existing is not None and existing.kind != "folder":
                raise ToolError(
                    ToolErrorCode.ALREADY_EXISTS, f"На месте папки {parent} уже есть файл"
                )
        for parent in parents:
            self._entries.setdefault(parent, _Entry("folder", "source", 1, _now()))
        self._entries[path] = entry
        return entry

    def _add_text(self, path: str, content: str, role: FileRole) -> None:
        """Файл проекта при создании фейка — с теми же проверками, что запись."""
        path = _valid(path)
        if path in self._entries:
            raise ValueError(f"Файл {path} задан дважды")
        size = _check_text(content)
        _check_text_type(path)
        self._check_project_size(size)
        entry = self._add(path, _Entry("text", role, 0, _now(), mime=TEXT_MIME))
        self._set_text(entry, content, size)

    def _add_binary(self, path: str, data: bytes, role: FileRole) -> None:
        """Картинка или документ: только типы 9.8, которые хранятся не текстом."""
        path = _valid(path)
        if path in self._entries:
            raise ValueError(f"Файл {path} задан дважды")
        mime = BINARY_FILE_TYPES.get(PurePosixPath(path).suffix.lower())
        if mime is None:
            raise ValueError(f"Файл {path} не загрузить: подходят {' '.join(BINARY_FILE_TYPES)}")
        self._check_project_size(len(data))
        self._last_version += 1
        self._add(
            path,
            _Entry("binary", role, self._last_version, _now(), len(data), data=data, mime=mime),
        )


def _now() -> datetime:
    return datetime.now(UTC)


def _valid(path: str) -> str:
    try:
        return validate_path(path)
    except InvalidPathError as error:
        raise ToolError(ToolErrorCode.INVALID_PATH, str(error)) from None


def _check_text(content: str) -> int:
    """Размер текста в байтах UTF-8; больше лимита или с нулевым символом — ToolError."""
    size = len(content.encode())
    if size > projects_service.TEXT_FILE_MAX_BYTES:
        raise ToolError(ToolErrorCode.PAYLOAD_TOO_LARGE, projects_service.file_too_large().message)
    if "\x00" in content:
        raise ToolError(ToolErrorCode.VALIDATION_ERROR, "В тексте не может быть нулевого символа")
    return size


def _check_text_type(path: str) -> None:
    if not is_text_file_type(path):
        raise ToolError(
            ToolErrorCode.UNSUPPORTED_FILE_TYPE,
            f"Файл {path} не сохранить текстом. Подходят: {' '.join(TEXT_FILE_EXTENSIONS)}",
        )


def _generated_file() -> ToolError:
    return ToolError(ToolErrorCode.FORBIDDEN, GENERATED_FILE_MESSAGE)


def _parents(path: str) -> list[str]:
    """Папки над путём, от верхней: a/b/c.tex → [a, a/b]."""
    parts = path.split("/")[:-1]
    return ["/".join(parts[: index + 1]) for index in range(len(parts))]


def _info(path: str, entry: _Entry) -> FileInfo:
    return FileInfo(
        path=path,
        kind=entry.kind,
        role=entry.role,
        mime=entry.mime,
        size=entry.size,
        version=entry.version,
        updated_at=entry.updated_at,
    )
