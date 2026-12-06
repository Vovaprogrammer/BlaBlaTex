"""Карта записки по сохранённому LaTeX, без выполнения команд TeX."""

from __future__ import annotations

import hashlib
import json
import re
from bisect import bisect_left
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from app.modules.checks.report import Heading, Report, Span, read_report
from app.modules.projects.paths import DEFENSE_PATHS
from app.modules.vkr_outline.schemas import (
    Caption,
    HeadingKind,
    Introduction,
    OutlineSection,
    SourceRange,
    VkrOutline,
)

_LEVELS: dict[str, tuple[int, HeadingKind]] = {
    "chapter": (0, "chapter"),
    "section": (1, "section"),
    "subsection": (2, "subsection"),
    "subsubsection": (3, "subsubsection"),
}
_SENTENCE = re.compile(r".+?(?:[.!?](?=\s+(?:[«\"(]*[А-ЯЁA-Z])|$)|$)")
_GOAL = re.compile(
    r"\b(?:цель(?:\s+(?:данной\s+)?(?:работы|исследования|ВКР|проекта))?\s*[:—–-]\s*"
    r"|целью\s+(?:данной\s+)?(?:работы|исследования|ВКР|проекта)\s+является\s+)",
    re.IGNORECASE,
)
_TASKS = re.compile(r"\bзадачи(?:\s+(?:работы|исследования|ВКР|проекта))?\s*:", re.IGNORECASE)
_MAX_EXCERPT = 400
_MAX_TASKS = 20


@dataclass(frozen=True)
class SourceFile:
    content: str
    version: int


@dataclass
class _Section:
    heading: Heading
    kind: HeadingKind
    level: int
    own_end: int
    end: int
    children: list[_Section] = field(default_factory=list)


def is_outline_source(path: str, main: str) -> bool:
    return path not in DEFENSE_PATHS and (path == main or path.lower().endswith(".tex"))


def outline_revision(main: str, hashes: Mapping[str, str]) -> str:
    payload = json.dumps([main, sorted(hashes.items())], ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def index_outline(
    main: str, files: Mapping[str, SourceFile], *, snapshot_revision: str | None = None
) -> VkrOutline:
    """Иерархия, фрагменты контекста и диапазоны из одного снимка файлов записки."""
    source_revision = snapshot_revision
    if source_revision is None:
        hashes = {
            path: hashlib.sha256(file.content.encode()).hexdigest() for path, file in files.items()
        }
        source_revision = outline_revision(main, hashes)
    report = read_report(main, {path: file.content for path, file in files.items()}, outline=True)
    headings = [
        heading
        for heading in report.headings
        if heading.name in _LEVELS and report.body.start <= heading.start < report.body.end
    ]

    roots: list[_Section] = []
    stack: list[_Section] = []
    for index, heading in enumerate(headings):
        level, kind = _LEVELS[heading.name]
        end = headings[index + 1].start if index + 1 < len(headings) else report.body.end
        section = _Section(heading, kind, level, end, report.body.end)
        while stack and stack[-1].level >= level:
            stack.pop().end = heading.start
        (stack[-1].children if stack else roots).append(section)
        stack.append(section)

    excluded = sorted(
        [
            *report.code,
            *report.math,
            *(Span(element.start, element.end) for element in report.elements),
            *(Span(env.start, env.end) for env in report.envs if env.name.startswith("tabular")),
        ],
        key=lambda span: span.start,
    )
    text = _visible_text(report, excluded)
    caption_elements = [
        element
        for element in report.elements
        if element.kind in ("figure", "table") and element.caption is not None
    ]
    caption_starts = [element.start for element in caption_elements]
    input_starts_by_end = {span.end: span.start for span in report.outline_inputs}
    introduction = Introduction()

    def ranges(span: Span) -> list[SourceRange]:
        return [
            SourceRange(path=path, start_line=first, end_line=last, version=files[path].version)
            for path, first, last in report.source_ranges(span)
        ]

    def section_ranges(start: int, end: int) -> list[SourceRange]:
        # Подключение файла следующего заголовка и пробелы перед ним
        # не входят в диапазон предыдущего раздела.
        while end > start:
            if report.source[end - 1].isspace():
                end -= 1
            elif end in input_starts_by_end:
                end = max(start, input_starts_by_end[end])
            else:
                break
        return ranges(Span(start, end))

    def render(section: _Section, position: str, *, nested: bool = False) -> OutlineSection:
        nonlocal introduction
        heading = section.heading
        title = report.show(heading.title)
        own = Span(min(heading.title.end + 1, section.own_end), section.own_end)
        if title.strip().casefold() == "введение":
            introduction = _introduction(report, text, Span(own.start, section.end))
        sentences = []
        if section.kind in ("subsection", "subsubsection") or nested:
            sentences = _sentences(text[own.start : own.end], 2)
        captions = []
        for element in caption_elements[
            bisect_left(caption_starts, own.start) : bisect_left(caption_starts, own.end)
        ]:
            if element.caption is None or element.kind not in ("figure", "table"):
                continue
            caption = report.show(element.caption)
            if caption:
                captions.append(
                    Caption(
                        kind=element.kind,
                        text=_excerpt(caption),
                        source=ranges(element.caption)[0],
                    )
                )
        return OutlineSection(
            section_id=f"{source_revision}.{position}",
            kind=section.kind,
            title=title,
            heading=ranges(Span(heading.start, heading.title.end + 1))[0],
            ranges=section_ranges(heading.start, section.end),
            own_ranges=section_ranges(heading.start, section.own_end),
            captions=captions,
            opening_sentences=sentences,
            children=[
                render(child, f"{position}.{i}", nested=True)
                for i, child in enumerate(section.children, start=1)
            ],
        )

    return VkrOutline(
        source_revision=source_revision,
        sections=[render(root, str(i)) for i, root in enumerate(roots, start=1)],
        introduction=introduction,
        incomplete=report.incomplete,
    )


def _visible_text(report: Report, excluded: Sequence[Span]) -> str:
    """Маскирует нетекстовые куски, сохраняя координаты для извлечения введения."""
    parts: list[str] = []
    cursor = 0
    for span in excluded:
        if span.end <= cursor:
            continue
        start = max(span.start, cursor)
        parts.append(report.plain[cursor:start])
        parts.append(" " * (span.end - start))
        cursor = span.end
    parts.append(report.plain[cursor:])
    return "".join(parts)


def _excerpt(text: str) -> str:
    return text if len(text) <= _MAX_EXCERPT else text[: _MAX_EXCERPT - 1].rstrip() + "…"


def _sentences(text: str, limit: int) -> list[str]:
    flat = " ".join(text.split())
    parts = []
    for sentence in _SENTENCE.finditer(flat):
        parts.append(_excerpt(sentence[0].strip()))
        if len(parts) == limit:
            break
    return parts


def _introduction(report: Report, text: str, span: Span) -> Introduction:
    start, end = span.start, span.end
    goal_marker = _GOAL.search(text, start, end)
    task_marker = _TASKS.search(text, start, end)
    goal = None
    if goal_marker is not None:
        goal_end = end
        if task_marker is not None and task_marker.start() >= goal_marker.end():
            goal_end = task_marker.start()
        sentences = _sentences(text[goal_marker.end() : goal_end], 1)
        goal = sentences[0] if sentences else None
    tasks: list[str] = []
    if task_marker is not None:
        for items in report.lists:
            if not items or not task_marker.end() <= items[0].start < end:
                continue
            if text[task_marker.end() : items[0].start].strip():
                break
            for item in items[:_MAX_TASKS]:
                value = _excerpt(" ".join(text[item.text.start : min(item.text.end, end)].split()))
                if value:
                    tasks.append(value)
            break
        if not tasks:
            paragraph = re.split(r"\n[ \t]*\n", text[task_marker.end() : end], maxsplit=1)[0]
            tasks = _sentences(paragraph, _MAX_TASKS)
    return Introduction(goal=goal, tasks=tasks)
