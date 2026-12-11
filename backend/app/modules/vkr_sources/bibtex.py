"""Генерация ресурса biblatex из карточек библиотеки."""

import re
from collections.abc import Iterable

from app.modules.templates.meta import escape_latex
from app.modules.vkr_sources.schemas import SourceKind, VkrSourceRecord

_BIB_TYPES: dict[SourceKind, str] = {
    "article": "article",
    "book": "book",
    "law": "legislation",
    "standard": "standard",
    "thesis": "thesis",
    "website": "online",
}


def _text(value: str) -> str:
    # Biber считает скобки в значении поля даже после обратной косой черты.
    return (
        escape_latex(value).replace(r"\{", r"\textbraceleft{}").replace(r"\}", r"\textbraceright{}")
    )


def _author(value: str) -> str:
    escaped = _text(value)
    # Дополнительная пара скобок сохраняет организацию с and как одно имя.
    return f"{{{escaped}}}" if re.search(r"\s+and\s+", value, re.IGNORECASE) else escaped


def _entry(key: str, record: VkrSourceRecord) -> str:
    fields = {
        "title": _text(record.title),
        "author": " and ".join(_author(author) for author in record.authors),
        "date": f"{record.year:04d}" if record.year is not None else None,
        "journaltitle": _text(record.publication or "") if record.kind == "article" else None,
        "series": _text(record.publication or "") if record.kind != "article" else None,
        "publisher": _text(record.publisher or ""),
        "volume": _text(record.volume or ""),
        "number": _text(record.issue or ""),
        "pages": _text(record.pages or ""),
        # DOI и URL — поля verbatim в biblatex, их не экранируют как обычный TeX-текст.
        "doi": record.doi,
        "isbn": record.isbn,
        "url": record.url,
        "urldate": record.accessed_on.isoformat() if record.accessed_on is not None else None,
    }
    pairs = [f"  {field} = {{{value}}}," for field, value in fields.items() if value]
    return "\n".join([f"@{_BIB_TYPES[record.kind]}{{{key},", *pairs, "}"])


def render_bibliography(entries: Iterable[tuple[str, VkrSourceRecord]]) -> str:
    return "\n".join(
        [
            "% Создаётся автоматически из библиотеки источников.",
            *(_entry(*row) for row in entries),
            "",
        ]
    )
