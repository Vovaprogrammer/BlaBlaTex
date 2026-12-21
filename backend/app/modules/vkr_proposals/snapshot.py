"""Текст и входы сборки, зафиксированные до начала чернового прогона."""

from collections.abc import Iterable
from difflib import SequenceMatcher
from uuid import UUID, uuid4

from pydantic import BaseModel, Field

from app.core.errors import AppError, ErrorCode
from app.modules.profiles.schemas import ProfileOut
from app.modules.projects.models import File
from app.modules.projects.schemas import Engine, FileInfo
from app.modules.projects.tools import MaterialStatus, TemplateGuide
from app.modules.vkr_proposals.schemas import VkrProposalHunk


class MaterialContext(BaseModel):
    status: MaterialStatus
    description: str | None
    text: str | None
    error: str | None


class SnapshotFile(BaseModel):
    info: FileInfo
    file_id: UUID | None
    content: str | None
    sha256: str | None
    in_build: bool
    material: MaterialContext | None = None

    @classmethod
    def from_file(cls, file: File, in_build: bool) -> "SnapshotFile":
        return cls(
            info=FileInfo.model_validate(file, from_attributes=True),
            file_id=file.id,
            content=file.content,
            sha256=file.blob_sha256,
            in_build=in_build,
        )

    def build_file(self) -> File:
        return File(
            path=self.info.path,
            kind=self.info.kind,
            role=self.info.role,
            mime=self.info.mime,
            size=self.info.size,
            content=self.content,
            blob_sha256=self.sha256,
        )


class Snapshot(BaseModel):
    main: str
    engine: Engine
    total_bytes: int
    files: dict[str, SnapshotFile] = Field(default_factory=dict)
    profile: ProfileOut | None = None
    guide: TemplateGuide | None = None


def _lines(text: str) -> list[str]:
    # Как в редакторе и ProjectTools, только перевод строки разделяет строки.
    parts = text.split("\n")
    return [part + "\n" for part in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def diff_files(
    base: dict[str, SnapshotFile], draft: dict[str, SnapshotFile]
) -> list[VkrProposalHunk]:
    hunks: list[VkrProposalHunk] = []
    for path in sorted(base.keys() | draft.keys()):
        old = base[path].content if path in base else None
        new = draft[path].content if path in draft else None
        if new == old:
            continue
        if new is None or old is None:
            hunks.append(_hunk(path, None if old is None else 1, old, new))
            continue
        a, b = _lines(old), _lines(new)
        for tag, start, end, new_start, new_end in SequenceMatcher(None, a, b).get_opcodes():
            if tag != "equal":
                hunks.append(
                    _hunk(path, start + 1, "".join(a[start:end]), "".join(b[new_start:new_end]))
                )
    return hunks


def apply_hunk(hunk: VkrProposalHunk, base: str | None, current: str | None) -> str | None:
    """Переносит изменение на текущие строки только при однозначном совпадении."""
    if hunk.before is None or hunk.after is None:
        if current == base:
            return hunk.after
        raise _stale()
    if current is None or base is None or hunk.start_line is None:
        raise _stale()
    original = _lines(base)
    edited = _lines(current)
    start = hunk.start_line - 1
    end = start + len(_lines(hunk.before))
    if "".join(original[start:end]) != hunk.before:
        raise _stale()
    position = start if base == current else _aligned_position(original, edited, start, end)
    finish = position + end - start
    if (
        position < 0
        or finish > len(edited)
        or "".join(edited[position:finish]) != hunk.before
        or (finish < len(edited) and hunk.after and not hunk.after.endswith("\n"))
    ):
        raise _stale()
    return "".join(edited[:position]) + hunk.after + "".join(edited[finish:])


def _aligned_position(base: list[str], current: list[str], start: int, end: int) -> int:
    if start < end and base[:end] == current[:end]:
        # От начала файла до фрагмента всё совпало. Правки ниже не сдвинули этот текст.
        return start
    # Работает за линейное время под замком проекта. Ближайшие уникальные
    # строки слева и справа должны согласиться, где остался исходный фрагмент.
    old_positions = _unique_positions(base)
    new_positions = _unique_positions(current)

    def anchor(indices: Iterable[int]) -> int | None:
        for index in indices:
            line = base[index]
            other = new_positions.get(line, -1)
            if old_positions[line] == index and other >= 0:
                return other - index
        return None

    left = anchor(range(start - 1, -1, -1))
    right = anchor(range(end, len(base)))
    before = left if left is not None else 0
    after = right if right is not None else len(current) - len(base)
    if before != after:
        raise _stale()
    if (
        left is None
        and right is None
        and base[:end] != current[:end]
        and base[start:] != current[start:]
    ):
        # У повторяющихся строк без ориентиров должен сохраниться контекст от края файла.
        raise _stale()
    return start + before


def _unique_positions(lines: list[str]) -> dict[str, int]:
    positions: dict[str, int] = {}
    for index, line in enumerate(lines):
        positions[line] = -1 if line in positions else index
    return positions


def _stale() -> AppError:
    return AppError(ErrorCode.PROPOSAL_CONFLICT, "Исходный фрагмент изменился.", 409)


def _hunk(path: str, line: int | None, before: str | None, after: str | None) -> VkrProposalHunk:
    return VkrProposalHunk(
        id=uuid4(),
        path=path,
        start_line=line,
        before=before,
        after=after,
        status="pending",
        changeset_id=None,
    )
