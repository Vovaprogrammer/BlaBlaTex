"""Перенос поддерживаемых узлов Pandoc в LaTeX для шаблона ВКР."""

import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from typing import cast

from pydantic import BaseModel, Field, JsonValue

from app.modules.templates.meta import escape_latex, one_line
from app.modules.vkr_imports.converter import ConvertedDocx, ImageData
from app.modules.vkr_imports.schemas import (
    VkrImportChapter,
    VkrImportCitation,
    VkrImportIssue,
    VkrImportReport,
)

_CITATION = re.compile(r"\[([1-9]\d{0,5})\]")
_NUMBERED_REFERENCE = re.compile(r"^\s*(?:\[([1-9]\d{0,5})\]|([1-9]\d{0,5})[.)])\s*(.+)")
_REFERENCE_HEADINGS = {
    "библиография",
    "литература",
    "список литературы",
    "список источников",
    "список использованной литературы",
    "список использованных источников",
    "references",
    "bibliography",
}
_FORMATS = {
    "Emph": "emph",
    "Strong": "textbf",
    "Underline": "underline",
    "Subscript": "textsubscript",
    "Superscript": "textsuperscript",
    "SmallCaps": "textsc",
}
_MATH_COMMANDS = frozenset(
    """
    frac dfrac tfrac binom sqrt overline underline hat widehat bar vec dot ddot
    times cdot div pm mp neq ne le ge leq geq approx sim equiv propto
    in ni notin subset subseteq supset supseteq cup cap setminus emptyset
    sum prod coprod int iint iiint oint lim sin cos tan cot arcsin arccos arctan
    sinh cosh tanh exp log ln min max inf sup gcd det mod bmod pmod
    alpha beta gamma delta epsilon varepsilon zeta eta theta vartheta iota kappa
    lambda mu nu xi pi varpi rho varrho sigma varsigma tau upsilon phi varphi chi psi omega
    Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega
    partial nabla infty ell hbar forall exists neg land lor implies iff
    rightarrow leftarrow leftrightarrow Rightarrow Leftarrow Leftrightarrow to mapsto
    left right middle lbrace rbrace langle rangle vert Vert lvert rvert lVert rVert
    mathrm mathit mathbf mathsf mathtt operatorname text mathcal textstyle displaystyle
    quad qquad thinspace medspace thickspace ldots cdots dots vdots ddots
    """.split()
)
_FORMULA_TOKEN = re.compile(r"\\([A-Za-z]+|[{},;! :|])|[{}]")
_FORMULA_CHARACTERS = re.compile(r"[^a-zA-Z0-9\u00a0-\ufffd \t{}^_.,:;+\-*/=<>!?'()|\[\]\\]")
IMAGE_PLACEHOLDER = r"\bbtImportImage"
CITATION_PLACEHOLDER = r"\bbtImportCitation"
MAX_ISSUES = 200
MAX_TREE_DEPTH = 64


class ImportedChapter(BaseModel):
    chapter_id: str
    title: str
    content: str


class ImportedDocument(BaseModel):
    chapters: list[ImportedChapter]
    references: dict[int, list[str]] = Field(default_factory=dict)
    occurrences: dict[int, int] = Field(default_factory=dict)


@dataclass
class Rendered:
    document: ImportedDocument
    report: VkrImportReport
    images: list[ImageData]


def _list(value: JsonValue) -> list[JsonValue]:
    return value if isinstance(value, list) else []


def _text(value: JsonValue) -> str:
    return value if isinstance(value, str) else ""


def _tag(value: JsonValue) -> str:
    return _text(value.get("t")) if isinstance(value, dict) else ""


def _children(value: JsonValue) -> JsonValue:
    return value.get("c") if isinstance(value, dict) else None


def _plain(value: JsonValue) -> str:
    words: list[str] = []
    pending = [value]
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            pending.extend(reversed(node))
        elif isinstance(node, dict):
            kind = _tag(node)
            contents = _children(node)
            if kind in {"Space", "SoftBreak", "LineBreak"}:
                words.append(" ")
            elif kind in {"Str", "Header", "Code", "Link", "Image", "Quoted", "Span"}:
                # Служебные атрибуты и адреса ссылок не входят в видимый текст.
                index = {"Header": 2, "Code": 1, "Link": 1, "Image": 1, "Quoted": 1, "Span": 1}.get(
                    kind
                )
                if index is None:
                    pending.append(contents)
                elif isinstance(contents, list) and len(contents) > index:
                    pending.append(contents[index])
            elif isinstance(contents, list):
                pending.append(contents)
        elif isinstance(node, str):
            words.append(node)
    return "".join(words)


def _heading(node: JsonValue) -> tuple[int, str] | None:
    contents = _list(_children(node))
    if _tag(node) != "Header" or len(contents) != 3 or type(contents[0]) is not int:
        return None
    return cast(int, contents[0]), one_line(_plain(contents[2]))


def _safe_formula(value: str) -> bool:
    if len(value) > 4000 or "^^" in value or _FORMULA_CHARACTERS.search(value):
        return False
    braces = 0
    position = 0
    for token in _FORMULA_TOKEN.finditer(value):
        if "\\" in value[position : token.start()]:
            return False
        command = token[1]
        if command is not None and command.isalpha() and command not in _MATH_COMMANDS:
            return False
        if command is None:
            braces += 1 if token[0] == "{" else -1
            if braces < 0:
                return False
        position = token.end()
    return braces == 0 and "\\" not in value[position:]


def _bibliography(block: JsonValue) -> Iterator[tuple[int, str]]:
    contents = _list(_children(block))
    if _tag(block) == "OrderedList" and len(contents) == 2:
        attributes = _list(contents[0])
        start = attributes[0] if attributes and type(attributes[0]) is int else 1
        for number, item in enumerate(_list(contents[1]), start=cast(int, start)):
            text = one_line(" ".join(_plain(part) for part in _list(item)))
            if text:
                yield number, text
    elif match := _NUMBERED_REFERENCE.match(one_line(_plain(block))):
        yield int(match[1] or match[2]), match[3]


def _split_bibliography(
    blocks: list[JsonValue],
) -> tuple[list[JsonValue], dict[int, list[str]], list[VkrImportIssue]]:
    body: list[JsonValue] = []
    references: dict[int, list[str]] = {}
    issues: list[VkrImportIssue] = []
    bibliography: int | None = None
    for index, block in enumerate(blocks, 1):
        header = _heading(block)
        if header is not None:
            if header[1].casefold().rstrip(".:") in _REFERENCE_HEADINGS:
                bibliography = header[0]
                continue
            if bibliography is not None and header[0] <= bibliography:
                bibliography = None
        if bibliography is None:
            body.append(block)
            continue
        records = list(_bibliography(block))
        if not records and _plain(block).strip():
            issues.append(
                VkrImportIssue(
                    code="unnumbered_reference",
                    location=f"Блок {index}",
                    reason="Строку литературы без номера проверьте и добавьте в библиотеку ВКР.",
                )
            )
        for number, record in records:
            references.setdefault(number, []).append(record[:2000])
    return body, references, issues


class Renderer:
    def __init__(self, images: dict[str, ImageData], issues: list[VkrImportIssue]) -> None:
        self.available_images = images
        self.images: dict[str, ImageData] = {}
        self.issues = list(issues[:MAX_ISSUES])
        self.omitted_issues = max(0, len(issues) - MAX_ISSUES)
        self.counts: Counter[str] = Counter()
        self.citations: Counter[int] = Counter()
        self.location = "Документ"

    def omit(self, code: str, reason: str) -> None:
        if len(self.issues) < MAX_ISSUES:
            self.issues.append(VkrImportIssue(code=code, location=self.location, reason=reason))
        else:
            self.omitted_issues += 1

    def marked_text(self, text: str) -> str:
        result: list[str] = []
        end = 0
        for match in _CITATION.finditer(text):
            number = int(match[1])
            self.citations[number] += 1
            result.append(escape_latex(text[end : match.start()]))
            result.append(f"{CITATION_PLACEHOLDER}{{{number}}}")
            end = match.end()
        result.append(escape_latex(text[end:]))
        return "".join(result)

    def inline(self, nodes: JsonValue, depth: int) -> str:
        if depth >= MAX_TREE_DEPTH:
            self.omit("nesting_limit", "Слишком глубокая вложенность оформления.")
            return escape_latex(_plain(nodes))
        return "".join(self._inline_node(node, depth) for node in _list(nodes))

    def _inline_node(self, node: JsonValue, depth: int) -> str:
        kind = _tag(node)
        value = _children(node)
        args = _list(value)
        if kind == "Str":
            return self.marked_text(_text(value))
        if kind in {"Space", "SoftBreak", "LineBreak"}:
            return " "
        if command := _FORMATS.get(kind):
            content = self.inline(value, depth + 1)
            self.counts["highlights"] += 1
            return f"\\{command}{{{content}}}"
        if kind == "Strikeout":
            self.omit("strikeout", "Зачёркивание опущено, текст сохранён.")
            return self.inline(value, depth + 1)
        if kind == "Code" and len(args) == 2:
            return f"\\texttt{{{escape_latex(_text(args[1]))}}}"
        if kind in {"Span", "Link", "Quoted"} and len(args) >= 2:
            text = self.inline(args[1], depth + 1)
            if kind == "Link":
                self.omit("hyperlink", "Адрес гиперссылки опущен, подпись сохранена.")
            return f"«{text}»" if kind == "Quoted" else text
        if kind == "Image":
            return self.image(args)
        if kind == "Math" and len(args) == 2:
            formula = _text(args[1])
            if not _safe_formula(formula):
                self.omit("formula", "Формула содержит неподдерживаемые команды или знаки.")
                return "[формула]"
            self.counts["formulas"] += 1
            if _tag(args[0]) == "DisplayMath":
                return f"\\[{formula}\\]"
            return f"\\({formula}\\)"
        if kind == "Note":
            content = self.blocks(value, depth + 1)
            self.counts["footnotes"] += 1
            return f"\\footnote{{{content.strip()}}}"
        self.omit("inline_element", "Встроенный элемент требует ручного переноса.")
        return escape_latex(_plain(node))

    def image(self, args: list[JsonValue]) -> str:
        target = _list(args[2]) if len(args) == 3 else []
        image = self.available_images.get(_text(target[0])) if target else None
        if image is None:
            self.omit("image", "Переносятся только встроенные изображения PNG и JPEG.")
            description = _plain(args[1]) if len(args) >= 2 else ""
            return f"[рисунок: {escape_latex(description)}]" if description else "[рисунок]"
        self.images[image.name] = image
        self.counts["illustrations"] += 1
        return (
            r"\includegraphics[width=.75\linewidth,height=.45\textheight,keepaspectratio]"
            f"{{{IMAGE_PLACEHOLDER}{{{image.name}}}}}"
        )

    def blocks(self, nodes: JsonValue, depth: int = 0) -> str:
        if depth >= MAX_TREE_DEPTH:
            self.omit("nesting_limit", "Слишком глубокая вложенность блоков.")
            return escape_latex(_plain(nodes))
        return "\n\n".join(body for node in _list(nodes) if (body := self.block(node, depth)))

    def block(self, node: JsonValue, depth: int = 0) -> str:
        kind = _tag(node)
        value = _children(node)
        args = _list(value)
        if kind in {"Plain", "Para"}:
            self.counts["paragraphs"] += 1
            return self.inline(value, depth + 1)
        if kind in {"BulletList", "OrderedList"}:
            return self.list_block(kind, args, depth)
        if kind == "Table":
            return self.table(args, depth)
        if kind == "Figure" and len(args) == 3:
            body = self.blocks(args[2], depth + 1)
            caption = _list(args[1])
            title = one_line(_plain(caption[-1])) if caption else ""
            label = f"\\caption{{{escape_latex(title)}}}\n" if title else ""
            if depth:
                self.omit("figure_layout", "Размещение вложенного рисунка изменено.")
                return body
            return f"\\begin{{figure}}[htbp]\n\\centering\n{body}\n{label}\\end{{figure}}"
        if kind in {"BlockQuote", "Div"}:
            children = args[1] if kind == "Div" and len(args) == 2 else value
            body = self.blocks(children, depth + 1)
            return f"\\begin{{quote}}\n{body}\n\\end{{quote}}" if kind == "BlockQuote" else body
        if kind == "CodeBlock" and len(args) == 2:
            return (
                r"\noindent\texttt{"
                + (r"}\par\noindent\texttt{".join(escape_latex(_text(args[1])).splitlines()))
                + "}"
            )
        if kind == "HorizontalRule":
            return r"\noindent\rule{\linewidth}{.4pt}"
        self.omit("block_element", "Блок требует ручного переноса.")
        return escape_latex(_plain(node))

    def list_block(self, kind: str, args: list[JsonValue], depth: int) -> str:
        ordered = kind == "OrderedList"
        items = _list(args[1]) if ordered and len(args) == 2 else args
        if depth >= 4:
            self.omit("list_depth", "Глубокая вложенность списка упрощена.")
            return "\n\n".join(self.blocks(item, depth + 1) for item in items)
        self.counts["lists"] += 1
        environment = "enumerate" if ordered else "itemize"
        attrs = _list(args[0]) if ordered and args else []
        start = attrs[0] if attrs and type(attrs[0]) is int else 1
        option = f"[start={start}]" if type(start) is int and 1 < start < 1_000_000 else ""
        body = "".join(f"\\item {self.blocks(item, depth + 1)}\n" for item in items)
        return f"\\begin{{{environment}}}{option}\n{body}\\end{{{environment}}}"

    def table(self, args: list[JsonValue], depth: int) -> str:
        rows = _simple_rows(args) if depth == 0 else None
        if rows is None:
            self.omit("complex_table", "Таблица со сложной структурой требует ручного переноса.")
            return "[таблица]"
        self.counts["tables"] += 1
        width = f"{0.78 / len(rows[0]):.3f}"
        columns = "|".join(f"p{{{width}\\linewidth}}" for _ in rows[0])
        rendered = [
            " & ".join(self.inline(cell, depth + 1) for cell in row) + r" \\ \hline" for row in rows
        ]
        caption = _list(args[1])
        title = one_line(_plain(caption[-1])) if caption else ""
        label = f"\\caption{{{escape_latex(title)}}}\n" if title else ""
        body = "\n".join(rendered)
        return (
            f"\\begin{{table}}[htbp]\n\\centering\n{label}\\begin{{tabular}}{{|{columns}|}}\n"
            f"\\hline\n{body}\n\\end{{tabular}}\n\\end{{table}}"
        )

    def make_chapters(self, blocks: list[JsonValue]) -> list[ImportedChapter]:
        levels = [heading[0] for block in blocks if (heading := _heading(block))]
        top = min(levels, default=1)
        chapters: list[ImportedChapter] = []
        title = "Импортированный текст"
        body: list[str] = []
        seen_heading = False

        def finish() -> None:
            chapters.append(
                ImportedChapter(
                    chapter_id=str(len(chapters) + 1),
                    title=title[:300],
                    content="\n\n".join(body).strip(),
                )
            )
            body.clear()

        for index, block in enumerate(blocks, 1):
            self.location = f"Блок {index}"
            heading = _heading(block)
            if heading is None:
                if text := self.block(block):
                    body.append(text)
                continue
            level, text = heading
            if level == top:
                if body or seen_heading:
                    finish()
                title = text or "Глава без названия"
                seen_heading = True
                continue
            command = "subsection" if level == top + 1 else "subsubsection"
            if level > top + 2:
                self.omit("heading_level", "Глубина вложенности подраздела уменьшена.")
            body.append(f"\\{command}{{{escape_latex(text)}}}")
        if body or seen_heading:
            finish()
        return chapters


def _simple_rows(args: list[JsonValue]) -> list[list[JsonValue]] | None:
    if len(args) != 6:
        return None
    columns = len(_list(args[2]))
    if not 1 <= columns <= 10:
        return None
    head, bodies, foot = (_list(args[index]) for index in (3, 4, 5))
    if len(head) != 2 or len(foot) != 2:
        return None
    rows = list(_list(head[1]))
    for body in map(_list, bodies):
        if len(body) != 4 or _list(body[2]):
            return None
        rows.extend(_list(body[3]))
    rows.extend(_list(foot[1]))
    result: list[list[JsonValue]] = []
    for row in map(_list, rows):
        if len(row) != 2 or len(cells := _list(row[1])) != columns:
            return None
        rendered: list[JsonValue] = []
        for cell in map(_list, cells):
            if len(cell) != 5 or cell[2] != 1 or cell[3] != 1:
                return None
            blocks = _list(cell[4])
            if len(blocks) > 1 or (blocks and _tag(blocks[0]) not in {"Plain", "Para"}):
                return None
            inline = _children(blocks[0]) if blocks else []
            if any(_tag(node) in {"Image", "Note"} for node in _list(inline)):
                return None
            rendered.append(inline)
        result.append(rendered)
    return result or None


def render(converted: ConvertedDocx) -> Rendered:
    blocks, references, issues = _split_bibliography(converted.blocks)
    renderer = Renderer(converted.images, [*converted.issues, *issues])
    chapters = renderer.make_chapters(blocks)
    report = VkrImportReport(
        chapters=[
            VkrImportChapter(chapter_id=chapter.chapter_id, title=chapter.title)
            for chapter in chapters
        ],
        issues=renderer.issues,
        **renderer.counts,
    )
    if renderer.omitted_issues:
        report.issues.append(
            VkrImportIssue(
                code="report_limit",
                location="Документ",
                reason=f"Сокращено записей отчёта: {renderer.omitted_issues}.",
            )
        )
    report.citations = [
        VkrImportCitation(
            number=number,
            occurrences=renderer.citations[number],
            reference=references[number][0] if number in references else None,
            cite_key=None,
            state="ambiguous" if len(references.get(number, [])) > 1 else "unresolved",
        )
        for number in sorted(renderer.citations.keys() | references.keys())
    ]
    doc = ImportedDocument(
        chapters=chapters,
        references=references,
        occurrences=dict(renderer.citations),
    )
    return Rendered(doc, report, list(renderer.images.values()))
