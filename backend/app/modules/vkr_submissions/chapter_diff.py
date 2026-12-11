"""Детерминированное сравнение строк в диапазонах двух замороженных карт."""

import hashlib
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from difflib import SequenceMatcher
from itertools import accumulate
from uuid import UUID

from app.modules.vkr_outline.schemas import OutlineSection, VkrOutline
from app.modules.vkr_proposals.snapshot import SnapshotFile
from app.modules.vkr_submissions.chapters import chapter_identity
from app.modules.vkr_submissions.comparison_schemas import (
    ChapterChange,
    VkrChapterChange,
    VkrComparisonChapter,
    VkrComparisonFragment,
    VkrComparisonHunk,
)

# Ограничиваем квадратичную работу на больших и повторяющихся текстах.
_MAX_LINE_PAIRS = 4_000_000


@dataclass(frozen=True)
class Chapter:
    section: OutlineSection
    position: int
    file_id: UUID | None
    identity: str
    lines: list[str]
    span_ends: list[int]

    def describe(self) -> VkrComparisonChapter:
        return VkrComparisonChapter(
            section_id=self.section.section_id,
            title=self.section.title,
            position=self.position,
            heading=self.section.heading,
        )

    def fragments(self, start: int, end: int) -> list[VkrComparisonFragment]:
        fragments = []
        index = bisect_right(self.span_ends, start)
        while start < end:
            span = self.section.ranges[index]
            span_start = self.span_ends[index - 1] if index else 0
            stop = min(end, self.span_ends[index])
            fragments.append(
                VkrComparisonFragment(
                    path=span.path,
                    start_line=span.start_line + start - span_start,
                    end_line=span.start_line + stop - span_start - 1,
                    version=span.version,
                    text="\n".join(self.lines[start:stop]),
                )
            )
            start = stop
            index += 1
        return fragments

    def body_key(self) -> tuple[UUID, bytes] | None:
        if self.file_id is None:
            return None
        digest = hashlib.sha256()
        has_body = False
        start = 0
        heading = self.section.heading
        for span, stop in zip(self.section.ranges, self.span_ends, strict=True):
            for line_number, line in enumerate(self.lines[start:stop], span.start_line):
                if (
                    span.path == heading.path
                    and heading.start_line <= line_number <= heading.end_line
                ):
                    continue
                digest.update(line.encode())
                digest.update(b"\n")
                has_body |= bool(line.strip())
            start = stop
        return (self.file_id, digest.digest()) if has_body else None


def _chapters(outline: VkrOutline, files: Mapping[str, SnapshotFile]) -> list[Chapter]:
    sources = {
        path: (files[path].content or "").split("\n")
        for path in {span.path for section in outline.sections for span in section.ranges}
    }

    def read_section(section: OutlineSection, position: int) -> Chapter:
        source = files[section.heading.path]
        lines: list[str] = []
        span_ends = []
        for span in section.ranges:
            lines.extend(sources[span.path][span.start_line - 1 : span.end_line])
            span_ends.append(len(lines))
        return Chapter(
            section,
            position,
            source.file_id,
            chapter_identity(source, section.title),
            lines,
            span_ends,
        )

    return [read_section(section, position) for position, section in enumerate(outline.sections, 1)]


def _group[K](
    chapters: Iterable[Chapter], key: Callable[[Chapter], K | None]
) -> dict[K, list[Chapter]]:
    grouped: dict[K, list[Chapter]] = defaultdict(list)
    for chapter in chapters:
        value = key(chapter)
        if value is not None:
            grouped[value].append(chapter)
    return grouped


def _match(
    before: list[Chapter], after: list[Chapter]
) -> tuple[dict[int, Chapter], set[int], set[int]]:
    pairs: dict[int, Chapter] = {}
    used: set[int] = set()

    def pair(old: Chapter, new: Chapter) -> None:
        pairs[new.position] = old
        used.add(old.position)

    old_keys = _group(before, lambda chapter: chapter.identity)
    new_keys = _group(after, lambda chapter: chapter.identity)
    ambiguous_old: set[int] = set()
    ambiguous_new: set[int] = set()
    for key in old_keys.keys() | new_keys.keys():
        old, new = old_keys.get(key, []), new_keys.get(key, [])
        if len(old) == len(new) == 1:
            pair(old[0], new[0])
        elif len(old) > 1 or len(new) > 1:
            ambiguous_old.update(chapter.position for chapter in old)
            ambiguous_new.update(chapter.position for chapter in new)

    old_files = _group(before, lambda chapter: chapter.file_id)
    new_files = _group(after, lambda chapter: chapter.file_id)
    for file_id in old_files.keys() & new_files.keys():
        old, new = old_files[file_id], new_files[file_id]
        if len(old) == len(new) == 1:
            if old[0].position not in used and new[0].position not in pairs:
                pair(old[0], new[0])

    unavailable_old = used | ambiguous_old
    old_bodies = _group(
        (chapter for chapter in before if chapter.position not in unavailable_old),
        Chapter.body_key,
    )
    new_bodies = _group(
        (
            chapter
            for chapter in after
            if chapter.position not in pairs and chapter.position not in ambiguous_new
        ),
        Chapter.body_key,
    )
    for key in old_bodies.keys() & new_bodies.keys():
        old, new = old_bodies[key], new_bodies[key]
        if len(old) == len(new) == 1:
            pair(old[0], new[0])
        else:
            ambiguous_old.update(chapter.position for chapter in old)
            ambiguous_new.update(chapter.position for chapter in new)
    return pairs, ambiguous_old, ambiguous_new


def _reordered(pairs: Mapping[int, Chapter]) -> set[int]:
    positions = sorted(pairs)
    previous_order = [pairs[position].position for position in positions]
    left = list(accumulate(previous_order, max))
    right = list(reversed(list(accumulate(reversed(previous_order), min))))
    return {
        position
        for position, old, upper, lower in zip(positions, previous_order, left, right, strict=True)
        if old < upper or old > lower
    }


def _hunks(before: Chapter | None, after: Chapter | None) -> list[VkrComparisonHunk]:
    old = before.lines if before else []
    new = after.lines if after else []
    if old == new:
        return []
    if len(old) * len(new) <= _MAX_LINE_PAIRS:
        opcodes = SequenceMatcher(None, old, new, autojunk=False).get_opcodes()
    else:
        start = _common(old, new)
        end = _common(reversed(old), reversed(new), limit=min(len(old), len(new)) - start)
        opcodes = [("replace", start, len(old) - end, start, len(new) - end)]
    return [
        VkrComparisonHunk(
            kind="insert" if i == j else "delete" if k == end else "replace",
            before=before.fragments(i, j) if before else [],
            after=after.fragments(k, end) if after else [],
        )
        for tag, i, j, k, end in opcodes
        if tag != "equal"
    ]


def _common(old: Iterable[str], new: Iterable[str], *, limit: int | None = None) -> int:
    count = 0
    for left, right in zip(old, new, strict=False):
        if count == limit or left != right:
            break
        count += 1
    return count


def _change(
    before: Chapter | None, after: Chapter | None, *, reordered: bool, ambiguous: bool
) -> VkrChapterChange | None:
    hunks = _hunks(before, after)
    changes: list[ChapterChange] = []
    if before is None:
        changes.append("added")
    elif after is None:
        changes.append("removed")
    else:
        if hunks:
            changes.append("edited")
        if before.section.title != after.section.title:
            changes.append("renamed")
        if reordered:
            changes.append("reordered")
        if list(dict.fromkeys(span.path for span in before.section.ranges)) != list(
            dict.fromkeys(span.path for span in after.section.ranges)
        ):
            changes.append("path_changed")
    if not changes:
        return None
    return VkrChapterChange(
        before=before.describe() if before else None,
        after=after.describe() if after else None,
        changes=changes,
        ambiguous_match=ambiguous,
        hunks=hunks,
    )


def compare_chapters(
    before: VkrOutline,
    after: VkrOutline,
    old_files: Mapping[str, SnapshotFile],
    new_files: Mapping[str, SnapshotFile],
) -> list[VkrChapterChange]:
    old, new = _chapters(before, old_files), _chapters(after, new_files)
    pairs, ambiguous_old, ambiguous_new = _match(old, new)
    reordered = _reordered(pairs)
    result = []
    for chapter in new:
        change = _change(
            pairs.get(chapter.position),
            chapter,
            reordered=chapter.position in reordered,
            ambiguous=chapter.position in ambiguous_new,
        )
        if change is not None:
            result.append(change)
    paired = {chapter.position for chapter in pairs.values()}
    for chapter in old:
        if chapter.position not in paired:
            removed = _change(
                chapter, None, reordered=False, ambiguous=chapter.position in ambiguous_old
            )
            assert removed is not None
            result.append(removed)
    return result
