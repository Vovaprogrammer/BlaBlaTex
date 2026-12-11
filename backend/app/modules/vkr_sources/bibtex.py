"""Генерация ресурса biblatex из карточек библиотеки."""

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


def _entry(key: str, record: VkrSourceRecord) -> str:
    fields = {
        "title": escape_latex(record.title),
        "author": " and ".join(escape_latex(author) for author in record.authors),
        "date": f"{record.year:04d}" if record.year is not None else None,
        "journaltitle": escape_latex(record.publication or "")
        if record.kind == "article"
        else None,
        "series": escape_latex(record.publication or "") if record.kind != "article" else None,
        "publisher": escape_latex(record.publisher or ""),
        "volume": escape_latex(record.volume or ""),
        "number": escape_latex(record.issue or ""),
        "pages": escape_latex(record.pages or ""),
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
