"""Нормализация идентификаторов и полей библиографии."""

import re
import unicodedata
from urllib.parse import unquote, urlsplit

import httpx

DOI_PATTERN = r"10\.[0-9]{4,9}/[^\s{}\\]+"
_DOI_PREFIX = re.compile(r"^doi:\s*", re.IGNORECASE)
_BAD_PERCENT = re.compile(r"%(?![0-9a-fA-F]{2})")
_DOI_HOSTS = frozenset({"doi.org", "dx.doi.org"})


def clean_text(value: str) -> str:
    """Убирает переносы и управляющие символы, включая нулевой байт, из значений полей."""
    visible = (
        " " if char.isspace() else char
        for char in value
        if char.isspace() or unicodedata.category(char) not in {"Cc", "Cf", "Cs"}
    )
    return " ".join("".join(visible).split())


def compare_text(value: str) -> str:
    return unicodedata.normalize("NFKC", clean_text(value)).casefold()


def normalize_doi(value: str) -> str | None:
    doi = _DOI_PREFIX.sub("", value.strip())
    if doi.lower().startswith(("http://", "https://")):
        if not doi.isprintable() or "\\" in doi:
            return None
        try:
            url = urlsplit(doi)
            if url.netloc.lower() not in _DOI_HOSTS or _BAD_PERCENT.search(url.path):
                return None
            # Экранирование относится только к пути URL. В самом DOI % может быть буквальным.
            doi = unquote(url.path.removeprefix("/"), encoding="utf-8", errors="strict")
        except ValueError:
            return None
    doi = doi.lower()
    return doi if len(doi) <= 250 and doi.isprintable() and re.fullmatch(DOI_PATTERN, doi) else None


def _isbn13_check(body: str) -> int:
    return -sum(int(digit) * (1 if index % 2 == 0 else 3) for index, digit in enumerate(body)) % 10


def normalize_isbn(value: str) -> str | None:
    isbn = re.sub(r"[\s-]", "", value).upper()
    if re.fullmatch(r"[0-9]{9}[0-9X]", isbn):
        final_digit = 10 if isbn[-1] == "X" else int(isbn[-1])
        if (
            sum(int(digit) * (10 - index) for index, digit in enumerate(isbn[:9])) + final_digit
        ) % 11:
            return None
        isbn13 = f"978{isbn[:9]}"
        return f"{isbn13}{_isbn13_check(isbn13)}"
    if re.fullmatch(r"97[89][0-9]{10}", isbn) and _isbn13_check(isbn[:-1]) == int(isbn[-1]):
        return isbn
    return None


def normalize_url(value: str) -> httpx.URL | None:
    """Проверяет синтаксис HTTP(S) URL. Для сетевого чтения ещё проверяется IP назначения."""
    try:
        if any(char.isspace() or ord(char) < 32 for char in value) or "\\" in value:
            return None
        url = httpx.URL(value)
        if url.scheme not in {"http", "https"} or not url.host or url.userinfo:
            return None
        url = url.copy_with(fragment=None)
        query = url.query.replace(b"{", b"%7B").replace(b"}", b"%7D")
        return url if query == url.query else url.copy_with(query=query)
    except httpx.InvalidURL:
        return None
