"""Неразрешённые ссылки в финальном логе записки и презентации."""

import re
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, replace

from app.modules.builds.log_parser import unwrap
from app.modules.checks.context import Context, Found
from app.modules.checks.report import Ref
from app.modules.projects.schemas import Engine

_UNRESOLVED = re.compile(
    r"^(?:LaTeX|Package [\w.-]+) Warning:[ \t]*"
    r"(?:There were undefined (?:references|citations)\b|"
    r"(?P<kind>Reference|Citation)[ \t]+(?P<subject>.+?)[ \t]+\bundefined\b(?P<tail>.*))",
    re.IGNORECASE | re.MULTILINE,
)
_KEY = re.compile(r"^[\x60'\u2018](.*?)[\x27\u2019](?:\s|$)")
_LINE = re.compile(r"\bon input line ([1-9]\d*)\b", re.IGNORECASE)
_MESSAGE = "В сборке есть неразрешённые ссылки или цитаты."


@dataclass(frozen=True)
class UnresolvedReference:
    kind: str
    key: str | None
    line: int | None


def unresolved_references(log: bytes, engine: Engine) -> Iterator[UnresolvedReference]:
    """Весь финальный лог, без ограничения числа предупреждений для интерфейса."""
    for match in _UNRESOLVED.finditer("\n".join(unwrap(log, engine))):
        kind = match["kind"]
        if kind is None:
            yield UnresolvedReference("", None, None)
            continue
        key = _KEY.match(match["subject"])
        line = _LINE.search(match["tail"])
        yield UnresolvedReference(
            "cite" if kind.casefold() == "citation" else "label",
            key[1] if key else None,
            int(line[1]) if line and len(line[1]) <= 8 else None,
        )


def merge_findings(context: Context, findings: list[Found]) -> list[Found]:
    build = context.build
    if build is None or build.status != "ok" or build.log is None or build.artifacts_missing:
        return findings
    warnings = tuple(unresolved_references(build.log, context.snapshot.engine))
    if not warnings:
        return findings

    refs: dict[tuple[str, str], list[Ref]] = defaultdict(list)
    for ref in context.report.refs:
        refs[ref.kind, ref.key].append(ref)
    found: dict[tuple[str | None, int | None, str | None], Found] = {}
    locations = {item.position: item for item in findings if item.check == "ref-broken"}
    replaced: set[int] = set()
    generic = False
    for warning in warnings:
        if not warning.kind:
            continue
        matching: dict[tuple[str, int], list[Ref]] = defaultdict(list)
        for ref in refs.get((warning.kind, warning.key or ""), []):
            file, line = context.report.locate(ref.start)
            if warning.line is None or line == warning.line:
                matching[file, line].append(ref)
        if len(matching) != 1:
            generic = True
            continue
        (file, line), candidates = next(iter(matching.items()))
        ref = candidates[0]
        location = (file, line, ref.key)
        if location not in found:
            item = locations.get(ref.start) or context.at(
                "ref-broken", ref.start, f"В сборке не разрешена ссылка «{ref.key}»."
            )
            found[location] = replace(item, level="error")
        replaced.update(candidate.start for candidate in candidates)
    if generic or not found:
        found[None, None, None] = Found("ref-broken", _MESSAGE, place="build", level="error")
    return [
        *(item for item in findings if item.check != "ref-broken" or item.position not in replaced),
        *found.values(),
    ]
