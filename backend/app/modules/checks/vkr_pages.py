"""Физический объём заключения и основного текста по SyncTeX выбранной сборки."""

import asyncio
from collections.abc import Iterator

from app.core.storage import BlobNotFoundError, Storage
from app.modules.builds.compiler import CompilerClient, CompilerError
from app.modules.builds.models import Build
from app.modules.builds.service import verified_source_pages
from app.modules.checks.engine import Assessment
from app.modules.checks.report import Report, Span
from app.modules.checks.schemas import CheckFinding

_LOOKUP_TIMEOUT_S = 20
_MAX_CONTENT_LINES = 100
_UNAVAILABLE = "Не удалось определить объём. Сверьте страницы от введения до конца заключения."


async def page_finding(
    storage: Storage, compiler: CompilerClient | None, build: Build, assessment: Assessment
) -> CheckFinding | None:
    structure = assessment.structure
    outcome = assessment.context.build
    if (
        structure is None
        or structure.introduction is None
        or structure.conclusion is None
        or structure.bibliography is None
        or outcome is None
        or outcome.status != "ok"
        or outcome.artifacts_missing
    ):
        return None

    report = assessment.context.report
    thesis = assessment.context.snapshot.thesis
    assert thesis is not None
    content = structure.conclusion.body
    headings = (
        structure.introduction.heading,
        structure.conclusion.heading,
        structure.bibliography,
    )
    count = None
    if compiler is not None and build.synctex_sha256 and build.pages:
        try:
            async with asyncio.timeout(_LOOKUP_TIMEOUT_S):
                locations = await asyncio.to_thread(
                    _locations, report, headings, content, thesis.stock_layout
                )
                if locations:
                    synctex = await storage.get(build.synctex_sha256)
                    count = await _measure(compiler, synctex, build.pages, *locations)
        except (BlobNotFoundError, CompilerError, TimeoutError):
            pass
    if count is not None and 40 <= count <= 50:
        return None
    message = (
        _UNAVAILABLE
        if count is None
        else (f"От введения до конца заключения {count} страниц. Ориентир для программы — 40–50.")
    )
    return CheckFinding(
        check="vkr-pages",
        level="warning",
        message=message,
        file=None,
        line=None,
        place="build",
        field=None,
    )


type SourceLine = tuple[str, int]
type SourceRange = tuple[str, int, int]
type Locations = tuple[list[SourceRange], list[SourceLine], list[set[SourceLine]]]


def _lines(report: Report, span: Span, visible: list[Span]) -> Iterator[SourceLine]:
    # Смотрим строки исходника, но игнорируем команды и комментарии без печатного текста.
    start = span.start
    index = 0
    while start < span.end:
        newline = report.source.find("\n", start, span.end)
        end = span.end if newline == -1 else newline + 1
        fragments: list[Span] = []
        text = report.plain[start:end]
        if text.strip():
            fragments.append(
                Span(start + len(text) - len(text.lstrip()), start + len(text.rstrip()))
            )
        while index < len(visible) and visible[index].end <= start:
            index += 1
        for position in range(index, len(visible)):
            fragment = visible[position]
            if fragment.start >= end:
                break
            fragments.append(Span(max(start, fragment.start), min(end, fragment.end)))
        for fragment in sorted(fragments, key=lambda span: span.start):
            for path, first, last in report.source_ranges(fragment):
                for line in range(first, last + 1):
                    yield path, line
        start = end


def _locations(
    report: Report,
    headings: tuple[Span, ...],
    content: Span,
    stock_layout: bool,
) -> Locations | None:
    if not _separate_bibliography(report, content, stock_layout):
        return None
    ranges: list[SourceRange] = []
    for heading in headings:
        locations = report.source_ranges(heading)
        if len(locations) != 1:
            return None
        ranges.append(locations[0])
    # Изображение и формула могут дать страницу без обычного текста.
    forced = sorted(
        [
            *(Span(use.start, use.start + 1) for use in report.uses),
            *report.math,
            *report.code,
        ],
        key=lambda span: span.start,
    )
    unique: dict[SourceLine, None] = {}
    for line in _lines(report, content, forced):
        unique[line] = None
        if len(unique) > _MAX_CONTENT_LINES:
            return None
    lines = list(unique)
    if not lines:
        return None
    floats = [
        set(
            _lines(
                report,
                Span(max(element.start, content.start), min(element.end, content.end)),
                forced,
            )
        )
        for element in report.elements
        if element.kind in ("figure", "table") and content.start <= element.start < content.end
    ]
    return ranges, lines, floats


def _separate_bibliography(report: Report, content: Span, stock_layout: bool) -> bool:
    if stock_layout and any(
        cmd.name == "usepackage"
        and cmd.start < report.body.start
        and cmd.argument is not None
        and "vkr-layout"
        in report.source[cmd.argument.start : cmd.argument.end].replace(" ", "").split(",")
        for cmd in report.commands
    ):
        return True
    return any(
        cmd.name in ("clearpage", "newpage")
        and content.start <= cmd.start < content.end
        and not report.plain[cmd.end : content.end].strip()
        for cmd in report.commands
    )


async def _measure(
    compiler: CompilerClient,
    synctex: bytes,
    pages: int,
    headings: list[SourceRange],
    content: list[SourceLine],
    floats: list[set[SourceLine]],
) -> int | None:
    starts: list[int] = []
    for path, first, last in headings:
        matched = await verified_source_pages(compiler, synctex, pages, path, first, last)
        if len(matched) != 1:
            return None
        starts.append(next(iter(matched)))
    introduction, conclusion, sources = starts
    if not 1 <= introduction < conclusion < sources <= pages:
        return None

    last_page = 0
    located: set[SourceLine] = set()
    for path, line in reversed(content):
        matched = await verified_source_pages(compiler, synctex, pages, path, line, line)
        if matched:
            if min(matched) < conclusion or max(matched) >= sources:
                return None
            located.add((path, line))
            last_page = max(last_page, max(matched))
    if not last_page or any(not located.intersection(lines) for lines in floats):
        return None
    # Если последний текст не сопоставился, достоверна только верхняя граница
    # перед списком. При пустом листе перед списком не угадываем его назначение.
    if content[-1] not in located and last_page != sources - 1:
        return None
    return last_page - introduction + 1
