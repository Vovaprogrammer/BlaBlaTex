"""Структура записки МТУСИ и текст разделов для нормоконтроля."""

import re
from bisect import bisect_left
from collections.abc import Iterator
from dataclasses import dataclass

from app.modules.checks.context import THESIS_FRONT, Context, Found
from app.modules.checks.report import Report, Span, group, include_target, optional

_ABSTRACT = "sections/abstract.tex"
_ORDER = (
    "Титул, задание, отзыв и рецензия",
    "Аннотация",
    "Содержание",
    "Введение",
    "Заключение",
    "Список использованных источников",
    "Приложения",
)
_FRONT, _SUMMARY, _TOC, _INTRO, _CONCLUSION, _SOURCES, _APPENDIX = range(len(_ORDER))
_HEADINGS = {
    "введение": _INTRO,
    "заключение": _CONCLUSION,
    "список использованных источников": _SOURCES,
    "список источников": _SOURCES,
}
_LAYOUT_IN_MACRO = re.compile(r"\\(?:section|input|include|appendix|tableofcontents)\b")
_ABSTRACT_TEXT = re.compile(r"\bаннотация\b", re.IGNORECASE)
_MARKERS = (
    ("проблему", (r"проблем*",)),
    ("актуальность", (r"актуальн*",)),
    ("степень разработанности", (r"разработанност*", r"изученност*")),
    ("место в науке и практике", (r"место в науке", r"научн* значимост*", r"значение для науки")),
    ("цель", (r"цель", r"целью", r"цели")),
    ("задачи", (r"задач*",)),
    ("объект", (r"объект*",)),
    ("предмет", (r"предмет*",)),
    ("методику и методологию", (r"метод*",)),
    ("практическую значимость", (r"практическ* значимост*", r"значение для практики")),
    ("структуру работы", (r"структур* работ*", r"работа состоит", r"в первой главе")),
)
_INTRO_MARKERS = tuple(
    (
        label,
        re.compile(
            r"\b(?:" + "|".join(marker.replace("*", r"[^\W\d_]*") for marker in markers) + r")\b"
        ),
    )
    for label, markers in _MARKERS
)


@dataclass(frozen=True)
class Section:
    title: str
    heading: Span
    body: Span


@dataclass(frozen=True)
class Structure:
    introduction: Section | None = None
    conclusion: Section | None = None
    bibliography: Span | None = None
    findings: tuple[Found, ...] = ()


def inspect(context: Context, stock_front: bool) -> Structure:
    report = context.report
    markers: list[tuple[int, Span]] = []
    chapters: list[tuple[str, Span]] = []
    uncertain = report.body.start if report.incomplete else None
    for cmd in report.commands:
        if cmd.name in ("newcommand", "renewcommand", "providecommand") and cmd.argument:
            pos = cmd.argument.end + 1
            for _ in range(2):
                option = optional(report.source, pos)
                if option is None:
                    break
                pos = option.end + 1
            definition = group(report.source, pos)
            if definition and _LAYOUT_IN_MACRO.search(
                report.source, definition.start, definition.end
            ):
                uncertain = cmd.start
        if not report.body.start <= cmd.start < report.body.end:
            continue
        if cmd.name in ("input", "include") and cmd.argument is not None:
            target = include_target(report.source[cmd.argument.start : cmd.argument.end])
            if target == THESIS_FRONT:
                markers.append((_FRONT, Span(cmd.start, cmd.argument.end + 1)))
                if not stock_front:
                    uncertain = cmd.start
        elif cmd.name == "tableofcontents":
            markers.append((_TOC, Span(cmd.start, cmd.end)))
        elif cmd.name == "appendix":
            markers.append((_APPENDIX, Span(cmd.start, cmd.end)))
        elif cmd.name.startswith("if") or cmd.name in ("InputIfFileExists", "includeonly"):
            uncertain = cmd.start

    for heading in report.headings:
        if heading.name != "section" or not report.body.start <= heading.start < report.body.end:
            continue
        span = Span(heading.start, heading.title.end + 1)
        title = report.show(heading.title)
        if report.source.startswith(r"\section*", heading.start):
            key = " ".join(title.casefold().split())
            if key in _HEADINGS:
                markers.append((_HEADINGS[key], span))
        else:
            chapters.append((title, span))

    for match in _ABSTRACT_TEXT.finditer(report.plain, report.body.start, report.body.end):
        start, end = match.span()
        if report.locate(start)[0] != _ABSTRACT:
            continue
        line_start = report.source.rfind("\n", 0, start) + 1
        line_end = report.source.find("\n", end)
        if line_end == -1:
            line_end = len(report.source)
        if report.show(Span(line_start, line_end)).casefold() == "аннотация":
            markers.append((_SUMMARY, Span(start, end)))

    if uncertain is not None:
        return Structure(
            findings=(
                context.at(
                    "vkr-order",
                    uncertain,
                    "Не удалось определить порядок частей ВКР. Сверьте его вручную.",
                ),
            )
        )

    markers.sort(key=lambda item: item[1].start)
    required = range(_SOURCES + 1)
    actual = [key for key, _ in markers]
    missing: list[Found] = []
    for key in required:
        if key not in actual:
            next_start = next((span.start for other, span in markers if other > key), None)
            message = f"В записке пропущен блок «{_ORDER[key]}». Добавьте его по порядку шаблона."
            if next_start is None:
                main = context.snapshot.main_file
                line = len(context.snapshot.texts.get(main, "").splitlines()) or 1
                found = Found("vkr-order", message, main, line)
            else:
                found = context.at("vkr-order", next_start, message)
            missing.append(found)
    if missing:
        return Structure(findings=tuple(missing))

    for key, (actual_key, span) in enumerate(markers):
        if key > _APPENDIX or actual_key != key:
            message = f"Проверьте порядок частей и повторы блока «{_ORDER[actual_key]}»."
            return Structure(findings=(context.at("vkr-order", span.start, message),))

    spans = dict(markers)
    introduction, conclusion = spans[_INTRO], spans[_CONCLUSION]
    appendix = spans.get(_APPENDIX)
    for _, chapter in chapters:
        if not (
            introduction.start < chapter.start < conclusion.start
            or (appendix is not None and chapter.start > appendix.start)
        ):
            return Structure(
                findings=(
                    context.at(
                        "vkr-order",
                        chapter.start,
                        "Разместите главы между введением и заключением.",
                    ),
                )
            )

    main_chapters = [(title, span) for title, span in chapters if span.start < conclusion.start]
    intro = Section(
        "Введение",
        introduction,
        Span(introduction.end, main_chapters[0][1].start if main_chapters else conclusion.start),
    )
    bibliography = spans[_SOURCES]
    final = Section("Заключение", conclusion, Span(conclusion.end, bibliography.start))
    summary = Section("Аннотация", spans[_SUMMARY], Span(spans[_SUMMARY].end, spans[_TOC].start))
    chapter_ends = [span.start for _, span in main_chapters[1:]]
    if main_chapters:
        chapter_ends.append(conclusion.start)
    sections = [
        summary,
        intro,
        *(
            Section(title, span, Span(span.end, end))
            for (title, span), end in zip(main_chapters, chapter_ends, strict=True)
        ),
        final,
    ]
    findings = list(_section_findings(context, sections, intro, len(main_chapters)))
    return Structure(intro, final, bibliography, tuple(findings))


def _text(report: Report, span: Span) -> str:
    pieces: list[str] = []
    start = span.start
    first = bisect_left(report.headings, span.start, key=lambda heading: heading.start)
    last = bisect_left(report.headings, span.end, lo=first, key=lambda heading: heading.start)
    for heading in report.headings[first:last]:
        pieces.append(report.show(Span(start, heading.start)))
        start = heading.title.end + 1
    pieces.append(report.show(Span(start, span.end)))
    return " ".join(piece for piece in pieces if piece)


def _section_findings(
    context: Context, sections: list[Section], intro: Section, chapter_count: int
) -> Iterator[Found]:
    if not 2 <= chapter_count <= 4:
        yield context.at(
            "vkr-chapters",
            intro.heading.start,
            f"Между введением и заключением {chapter_count} нумерованных глав. Нужно от 2 до 4.",
        )
    for section in sections:
        if not _text(context.report, section.body):
            yield context.at(
                "section-empty", section.heading.start, f"Раздел «{section.title}» пуст."
            )

    text = _text(context.report, intro.body).casefold().replace("ё", "е")
    if text:
        missing = [label for label, pattern in _INTRO_MARKERS if not pattern.search(text)]
        if missing:
            yield context.at(
                "vkr-intro",
                intro.heading.start,
                f"Во введении не нашли явного указания на {', '.join(missing)}. "
                "Проверьте формулировки.",
            )
