"""Подготовка исходников до запуска latexdiff."""

import io
import time
from pathlib import Path

import pytest

from app.archive import DeadlineExceeded, extract_project
from app.diff import _expand
from tests.support import make_tar


def test_standalone_input_preserves_paragraph_and_optional_file(tmp_path: Path) -> None:
    (tmp_path / "main.tex").write_text(
        "Before\n\\input{part}\nAfter\n"
        "\\IfFileExists{optional.tex}{\\input{optional.tex}}{Fallback.}\n",
        encoding="utf-8",
    )
    (tmp_path / "part.tex").write_text("Middle\n", encoding="utf-8")
    result = io.StringIO()
    _expand(tmp_path, "main.tex", result, time.monotonic() + 10)
    assert result.getvalue() == "Before\nMiddle\nAfter\nFallback.\n"


def test_expired_diff_archive_is_never_extracted(tmp_path: Path) -> None:
    archive = io.BytesIO(make_tar({"main.tex": "Hello"}))
    target = tmp_path / "src"
    with pytest.raises(DeadlineExceeded):
        extract_project(archive, target, deadline=time.monotonic() - 1)
    assert not target.exists()
