"""Сопоставление глав между неизменяемыми редакциями."""

import hashlib
import json
from collections import Counter
from collections.abc import Mapping

from pydantic import BaseModel

from app.modules.vkr_outline.schemas import VkrOutline
from app.modules.vkr_proposals.snapshot import SnapshotFile


class ChapterRevision(BaseModel):
    # Неоднозначную главу проверяют отдельно в каждой отправке.
    identity: str | None
    digest: str


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()


def chapter_identity(file: SnapshotFile, title: str) -> str:
    return _digest([str(file.file_id), " ".join(title.casefold().split())])


def chapter_revisions(
    outline: VkrOutline,
    files: Mapping[str, SnapshotFile],
) -> dict[str, ChapterRevision]:
    keys = {
        section.section_id: chapter_identity(files[section.heading.path], section.title)
        for section in outline.sections
    }
    counts = Counter(keys.values())
    chapter_paths = {span.path for chapter in outline.sections for span in chapter.ranges}
    lines = {path: (files[path].content or "").split("\n") for path in chapter_paths}
    shared = _digest(
        [
            (path, file.sha256 or hashlib.sha256((file.content or "").encode()).hexdigest())
            for path, file in sorted(files.items())
            if path not in chapter_paths
        ]
    )
    return {
        chapter.section_id: ChapterRevision(
            identity=keys[chapter.section_id] if counts[keys[chapter.section_id]] == 1 else None,
            digest=_digest(
                [
                    shared,
                    [
                        lines[span.path][span.start_line - 1 : span.end_line]
                        for span in chapter.ranges
                    ],
                ]
            ),
        )
        for chapter in outline.sections
    }
