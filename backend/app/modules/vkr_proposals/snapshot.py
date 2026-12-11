"""Текст и входы сборки, зафиксированные до начала чернового прогона."""

from difflib import SequenceMatcher
from uuid import UUID, uuid4

from pydantic import BaseModel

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
    files: dict[str, SnapshotFile]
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
    position = start
    if base != current:
        position = _aligned_position(original, edited, start, end)
        # При повторах сравнение с другого конца выявляет неоднозначный перенос.
        same_width = end - start
        from_end = _aligned_position(
            original[::-1], edited[::-1], len(original) - end, len(original) - start
        )
        if position != len(edited) - from_end - same_width:
            raise _stale()
    return "".join(edited[:position]) + hunk.after + "".join(edited[position + end - start :])


def _aligned_position(base: list[str], current: list[str], start: int, end: int) -> int:
    positions: set[int] = set()
    for tag, a, b, x, _ in SequenceMatcher(None, base, current).get_opcodes():
        if tag == "insert" and start == end == a:
            # Студент уже вставил свои строки в ту же позицию.
            raise _stale()
        if tag == "equal" and a <= start <= end <= b:
            positions.add(x + start - a)
    if len(positions) != 1:
        raise _stale()
    return positions.pop()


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
