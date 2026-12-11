"""ProjectTools, у которых записи, чтение исходников и компиляция идут через черновик."""

import asyncio
from datetime import UTC, datetime
from pathlib import PurePosixPath
from uuid import UUID

from app.core.errors import AppError
from app.core.storage import BlobNotFoundError, Storage
from app.modules.builds import service as builds
from app.modules.builds.compiler import CompilerClient
from app.modules.builds.schemas import BuildError
from app.modules.checks.schemas import CheckResult
from app.modules.profiles.schemas import ProfileOut
from app.modules.projects import service as projects
from app.modules.projects.paths import DEFENSE_PATHS, InvalidPathError, validate_path
from app.modules.projects.schemas import FileInfo
from app.modules.projects.tools import (
    DEFAULT_MATERIAL_LIMIT,
    DEFAULT_MAX_RESULTS,
    BuildResult,
    EditResult,
    FileText,
    ImageData,
    MaterialInfo,
    MaterialText,
    SearchHit,
    TemplateGuide,
    ToolError,
    ToolErrorCode,
    check_image,
    check_search,
    material_not_found,
    material_not_ready,
    material_slice,
    not_text_file,
    read_lines,
    replace_once,
    search_texts,
)
from app.modules.vkr_outline.index import SourceFile, index_outline, is_outline_source
from app.modules.vkr_outline.schemas import VkrOutline, VkrSearchOut
from app.modules.vkr_outline.search import search_outline
from app.modules.vkr_proposals.snapshot import Snapshot, SnapshotFile


class ProposalTools:
    """Входы прогона и редактируемый слой загружаются из одного снимка."""

    def __init__(
        self,
        proposal_id: UUID,
        snapshot: Snapshot,
        storage: Storage,
        compiler: CompilerClient,
    ) -> None:
        self.proposal_id = proposal_id
        self.snapshot = snapshot
        self.files = dict(snapshot.files)
        self._size = snapshot.total_bytes
        self._storage = storage
        self._compiler = compiler
        self._revision = 0
        self._compiled_revision = -1
        self._build: BuildResult | None = None
        self.preview: bytes | None = None

    async def list_files(self) -> list[FileInfo]:
        return [file.info for _, file in sorted(self.files.items())]

    async def read_file(
        self, path: str, start_line: int | None = None, end_line: int | None = None
    ) -> FileText:
        file = self._find(path)
        if file.content is None:
            raise not_text_file(path)
        return read_lines(file.info.path, file.info.version, file.content, start_line, end_line)

    async def search(self, query: str, max_results: int = DEFAULT_MAX_RESULTS) -> list[SearchHit]:
        check_search(query, max_results)
        return await asyncio.to_thread(
            search_texts, sorted(self._texts().items()), query, max_results
        )

    async def get_vkr_outline(self) -> VkrOutline:
        return await asyncio.to_thread(index_outline, self.snapshot.main, self._outline_sources())

    async def search_vkr_sources(
        self,
        query: str,
        max_results: int = DEFAULT_MAX_RESULTS,
        *,
        section_id: str | None = None,
        source_revision: str | None = None,
    ) -> VkrSearchOut:
        try:
            return await asyncio.to_thread(
                search_outline,
                self.snapshot.main,
                self._outline_sources(),
                query,
                max_results,
                section_id=section_id,
                source_revision=source_revision,
            )
        except AppError as error:
            raise ToolError(ToolErrorCode(error.code), error.message, error.details) from None

    async def write_file(self, path: str, content: str) -> FileInfo:
        path = _path(path)
        existing = self.files.get(path)
        parents = [str(parent) for parent in PurePosixPath(path).parents if str(parent) != "."]
        if existing is not None and existing.info.kind == "folder":
            raise ToolError(ToolErrorCode.ALREADY_EXISTS, projects.PATH_TAKEN_MESSAGE)
        if any(
            parent in self.files and self.files[parent].info.kind != "folder" for parent in parents
        ):
            raise ToolError(ToolErrorCode.ALREADY_EXISTS, projects.PATH_TAKEN_MESSAGE)
        if existing is not None:
            self._require_editable(existing)
        try:
            size = projects.validate_source_text(path, content)
        except AppError as error:
            raise ToolError(ToolErrorCode(error.code), error.message, error.details) from None
        new_size = self._size - (existing.info.size if existing else 0) + size
        if new_size > projects.PROJECT_MAX_BYTES:
            raise ToolError(ToolErrorCode.PAYLOAD_TOO_LARGE, "Проект превысит лимит 200 МБ.")
        self._size = new_size
        self._revision += 1
        now = datetime.now(UTC)
        version = (existing.info.version if existing else 0) + self._revision
        info = FileInfo(
            path=path,
            kind="text",
            role="source",
            mime=projects.TEXT_MIME,
            size=size,
            version=version,
            updated_at=now,
        )
        self.files[path] = SnapshotFile(
            info=info,
            file_id=existing.file_id if existing else None,
            content=content,
            sha256=None,
            in_build=True,
        )
        for parent in parents:
            if parent not in self.files:
                directory = FileInfo(
                    path=parent,
                    kind="folder",
                    role="source",
                    mime=None,
                    size=0,
                    version=version,
                    updated_at=now,
                )
                self.files[parent] = SnapshotFile(
                    info=directory, file_id=None, content=None, sha256=None, in_build=False
                )
        return info

    async def edit_file(self, path: str, old: str, new: str) -> EditResult:
        file = self._find(path)
        self._require_editable(file)
        if file.content is None:
            raise not_text_file(path)
        content, line = replace_once(file.content, old, new)
        return EditResult(file=await self.write_file(path, content), line=line)

    async def delete_file(self, path: str) -> None:
        file = self._find(path)
        self._require_editable(file)
        del self.files[file.info.path]
        self._size -= file.info.size
        self._revision += 1

    async def compile(self) -> BuildResult:
        if self._compiled_revision == self._revision and self._build is not None:
            return self._build
        revision = self._revision
        files = [
            file.build_file()
            for file in self.files.values()
            if file.in_build and file.info.path not in DEFENSE_PATHS
        ]
        build, self.preview = await builds.compile_snapshot(
            self._storage, self._compiler, files, self.snapshot.main, self.snapshot.engine
        )
        errors = [BuildError.model_validate(error) for error in build.errors]
        self._build = BuildResult.model_validate(
            {
                "status": build.status,
                "build_id": self.proposal_id,
                "pages": build.pages,
                "errors": errors,
                "warnings_count": sum(error.severity == "warning" for error in errors),
            }
        )
        self._compiled_revision = revision
        return self._build

    async def list_materials(self) -> list[MaterialInfo]:
        return [
            MaterialInfo(
                path=path,
                mime=file.info.mime,
                size=file.info.size,
                status=file.material.status if file.material else "pending",
                description=file.material.description if file.material else None,
            )
            for path, file in sorted(self.snapshot.files.items())
            if file.info.role == "material" and file.info.kind != "folder"
        ]

    async def read_material(
        self, path: str, offset: int = 0, limit: int = DEFAULT_MATERIAL_LIMIT
    ) -> MaterialText:
        file = self.snapshot.files.get(_path(path))
        if file is None or file.info.role != "material" or file.info.kind == "folder":
            raise material_not_found()
        material = file.material
        if material is None:
            raise material_not_ready("pending")
        if material.status != "ready":
            raise material_not_ready(material.status, material.error)
        return material_slice(material.text or "", offset, limit)

    async def get_image(self, path: str) -> ImageData:
        file = self._find(path)
        check_image(file.info.path)
        if file.sha256 is None or file.info.mime is None:
            raise not_text_file(path)
        try:
            data = await self._storage.get(file.sha256)
        except BlobNotFoundError:
            raise ToolError(
                ToolErrorCode.NOT_FOUND, "Изображение не найдено в хранилище."
            ) from None
        return ImageData(data=data, mime=file.info.mime)

    async def get_template_guide(self) -> TemplateGuide:
        if self.snapshot.guide is None:
            raise ToolError(ToolErrorCode.NOT_FOUND, "Шаблон не найден в снимке проекта.")
        return self.snapshot.guide

    async def get_profile(self) -> ProfileOut:
        if self.snapshot.profile is None:
            raise ToolError(ToolErrorCode.NOT_FOUND, "Профиль не найден в снимке проекта.")
        return self.snapshot.profile

    async def run_checks(self) -> CheckResult:
        raise ToolError(
            ToolErrorCode.FORBIDDEN,
            "Черновые правки проверяются сборкой черновика. Используйте инструмент compile.",
        )

    def _find(self, path: str) -> SnapshotFile:
        file = self.files.get(_path(path))
        if file is None:
            raise ToolError(ToolErrorCode.NOT_FOUND, projects.FILE_NOT_FOUND_MESSAGE)
        return file

    def _texts(self) -> dict[str, str]:
        return {path: file.content for path, file in self.files.items() if file.content is not None}

    def _outline_sources(self) -> dict[str, SourceFile]:
        return {
            path: SourceFile(file.content, file.info.version)
            for path, file in self.files.items()
            if file.content is not None
            and file.info.role == "source"
            and is_outline_source(path, self.snapshot.main)
        }

    @staticmethod
    def _require_editable(file: SnapshotFile) -> None:
        if file.info.role != "source":
            raise ToolError(ToolErrorCode.FORBIDDEN, "Этот файл в предложении менять нельзя.")
        if file.info.kind != "text":
            raise not_text_file(file.info.path)


def _path(path: str) -> str:
    try:
        return validate_path(path)
    except InvalidPathError as error:
        raise ToolError(ToolErrorCode.INVALID_PATH, str(error)) from None
