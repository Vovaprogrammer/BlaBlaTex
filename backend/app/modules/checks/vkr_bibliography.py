"""Цитаты biblatex из исходников и ресурсов того же снимка."""

import re
from collections import Counter
from collections.abc import Iterator

from app.modules.checks import elements
from app.modules.checks.context import Context, Found
from app.modules.checks.report import Command, argument_path, group, key_values, optional
from app.modules.templates.meta import LIBRARY_BIB_PATH
from app.modules.templates.registry import META_FILE

_ENTRY = re.compile(r"(?m)^[ \t]*%[^\n]*|@([a-zA-Z]+)\s*([({])")
_KEY = re.compile(r"\s*([^,\s{}()\\]+)\s*(?=,|[})])")
_DELIMITER = re.compile(r'\\.|[{}()"]')
_CITATION = re.compile(r"(?:[a-zA-Z]*cite[a-zA-Z]*|[a-zA-Z]*cites)\Z", re.IGNORECASE)
_META_LIBRARY = r"\addbibresource{" + LIBRARY_BIB_PATH + "}"


def _entry_end(source: str, opening: int, delimiter: str) -> int | None:
    if delimiter == "{":
        block = group(source, opening)
        return block.end + 1 if block is not None else None
    depth = 0
    quoted = False
    for token in _DELIMITER.finditer(source, opening + 1):
        if token[0] == "{":
            depth += 1
        elif token[0] == "}" and depth:
            depth -= 1
        elif token[0] == '"' and not depth:
            quoted = not quoted
        elif token[0] == ")" and not depth and not quoted:
            return token.end()
    return None


def _bib_keys(source: str) -> list[str] | None:
    keys: list[str] = []
    cursor = 0
    while entry := _ENTRY.search(source, cursor):
        cursor = entry.end()
        if entry[1] is None:
            continue
        end = _entry_end(source, entry.end() - 1, entry[2])
        if end is None:
            return None
        cursor = end
        if entry[1].casefold() not in ("comment", "string", "preamble"):
            key = _KEY.match(source, entry.end(), end)
            if key is None:
                return None
            keys.append(key[1])
    return keys


def _options(source: str, cmd: Command) -> dict[str, str]:
    span = optional(source, cmd.end)
    if span is None:
        return {}
    values = source[span.start : span.end]
    return {key: values[left:right].strip() for key, (left, right) in key_values(values).items()}


def _argument(source: str, command: Command) -> str:
    return (
        source[command.argument.start : command.argument.end].strip()
        if command.argument is not None
        else ""
    )


def inspect(context: Context, bibliography_position: int | None) -> list[Found]:
    report = context.report
    source = report.source
    commands = report.commands
    packages = [
        cmd
        for cmd in commands
        if cmd.name in ("usepackage", "RequirePackage")
        and "biblatex" in _argument(source, cmd).replace(" ", "").split(",")
    ]
    resources = {
        argument_path(_argument(source, cmd)) for cmd in commands if cmd.name == "addbibresource"
    }
    meta = context.snapshot.texts.get(META_FILE, "")
    if (
        _META_LIBRARY in meta
        and LIBRARY_BIB_PATH in context.snapshot.files
        and any(
            cmd.name == "input"
            and _argument(source, cmd) in ("meta", "meta.tex")
            and cmd.start < report.body.start
            for cmd in commands
        )
    ):
        resources.add(LIBRARY_BIB_PATH)

    texts = context.snapshot.texts
    key_lists = [_bib_keys(texts[path]) for path in sorted(resources & texts.keys())]
    resources_read = resources <= texts.keys() and all(keys is not None for keys in key_lists)
    keys = Counter(key for parsed in key_lists if parsed is not None for key in parsed)
    citations = [
        ref
        for ref in report.refs
        if ref.kind == "cite" and report.body.start <= ref.start < report.body.end
    ]
    cited = {ref.key for ref in citations}
    missing = [ref for ref in citations if ref.key not in keys] if resources_read else []
    findings = [
        context.at(
            "ref-broken", ref.start, f"Ключ «{ref.key}» отсутствует в подключённых источниках."
        )
        for ref in missing
    ]

    prints = [
        cmd
        for cmd in commands
        if cmd.name == "printbibliography" and report.body.start <= cmd.start < report.body.end
    ]
    forced = any(
        key.strip() not in cited
        for cmd in commands
        if cmd.name == "nocite"
        for key in _argument(source, cmd).split(",")
        if key.strip()
    )
    position = bibliography_position if bibliography_position is not None else report.body.end
    sorting = len(packages) == 1 and _options(source, packages[0]).get("sorting") == "none"
    if not sorting or not prints or forced:
        findings.append(
            context.at(
                "bib-order",
                position,
                "Используйте сортировку по первой ссылке, вывод списка и "
                "только процитированные записи.",
            )
        )

    unsupported = (
        len(packages) != 1
        or not resources
        or not resources_read
        or bool(report.bibitems)
        or any(keys[key] > 1 for key in cited)
        or len(prints) > 1
        or any(set(_options(source, cmd)) - {"heading", "title"} for cmd in prints)
        or any(
            cmd.name
            in ("bibliography", "addglobalbib", "addsectionbib", "ExecuteBibliographyOptions")
            or (_CITATION.fullmatch(cmd.name) and cmd.name not in ("cite", "nocite"))
            or (cmd.name == "cite" and cmd.argument is None)
            for cmd in commands
        )
        or any(env.name in ("refsection", "refsegment", "refcontext") for env in report.envs)
    )
    if unsupported:
        findings.append(
            context.at(
                "vkr-sources",
                position,
                "Не удалось посчитать источники. Сверьте цитаты и список вручную.",
            )
        )
    elif (count := sum(keys[key] == 1 for key in cited)) < 10:
        findings.append(
            context.at(
                "vkr-sources", position, f"Процитировано источников: {count}. Нужно не меньше 10."
            )
        )
    return findings


def label_findings(context: Context) -> Iterator[Found]:
    report = context.report
    defined = {label.key for label in report.labels}
    for ref in report.refs:
        if ref.kind == "label" and ref.key not in defined:
            yield context.at("ref-broken", ref.start, f"Метка «{ref.key}» не найдена в исходниках.")
    yield from elements.repeated_labels(context)
