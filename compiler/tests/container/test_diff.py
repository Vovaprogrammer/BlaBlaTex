"""Цветной diff многофайловой записки на настоящем компиляторе."""

import io
import json
import tarfile

import httpx
import pytest

from tests.support import REPO_DIR, SIMPLE_DOC, Compiler, make_tar

pytestmark = pytest.mark.container


def _diff(
    compiler: Compiler, old: dict[str, str | bytes], new: dict[str, str | bytes]
) -> httpx.Response:
    return httpx.post(
        f"{compiler.url}/compile/diff",
        files={
            "from_archive": ("from.tar.gz", make_tar(old), "application/gzip"),
            "to_archive": ("to.tar.gz", make_tar(new), "application/gzip"),
        },
        data={"from_main": "main.tex", "to_main": "main.tex"},
        timeout=120,
    )


def _result(response: httpx.Response) -> tuple[dict[str, object], dict[str, bytes]]:
    assert response.status_code == 200 and response.headers["content-type"] == "application/gzip"
    with tarfile.open(fileobj=io.BytesIO(response.content), mode="r:gz") as archive:
        files = {
            entry.name: stream.read()
            for entry in archive
            if (stream := archive.extractfile(entry)) is not None
        }
    return json.loads(files["result.json"]), files


def test_diff_mtuci_thesis_with_figures_and_bibliography(compiler: Compiler) -> None:
    templates = REPO_DIR / "templates"
    template = templates / "mtuci-vkr"
    old: dict[str, str | bytes] = {
        path.relative_to(template).as_posix(): path.read_bytes()
        for path in template.rglob("*")
        if path.suffix in {".tex", ".sty", ".bib"}
    }
    old["meta.tex"] = old.pop("meta.sample.tex")
    old["main.tex"] = (
        (template / "main.tex")
        .read_text(encoding="utf-8")
        .replace(r"\input{meta}", "\\graphicspath{{figures/}}\n\\input{meta}")
    )
    old["mtuci-report.cls"] = (templates / "_shared" / "mtuci-report.cls").read_bytes()
    graphic = (templates / "_shared" / "mtuci-brand" / "mtuci-pattern-light.pdf").read_bytes()
    old["figures/common.pdf"] = graphic
    old["figures/removed.pdf"] = graphic
    old["sections/analysis.tex"] = (
        "\\section{Анализ предметной области}\n"
        "\\input{sections/part}\n"
        "\\includegraphics[width=1cm]{common}\n"
        "\\includegraphics[width=1cm]{removed}\n"
    )
    old["sections/part.tex"] = r"Исходное описание. Источник \cite{source}."
    old["references.bib"] = "@book{source, title={Old reference}, author={D. Example}, year={2020}}"
    new = {
        **old,
        "sections/analysis.tex": str(old["sections/analysis.tex"]).replace(
            "\\includegraphics[width=1cm]{removed}\n", ""
        ),
        "sections/part.tex": r"Уточнённое описание. Источник \cite{source}.",
        "references.bib": "@book{source, title={New reference}, author={D. Example}, year={2026}}",
    }
    del new["figures/removed.pdf"]
    result, files = _result(_diff(compiler, old, new))
    log = files["output.log"].decode(errors="replace")
    assert result["status"] == "ok" and result["stage"] is None, log[-5000:]
    assert files["output.pdf"].startswith(b"%PDF-")
    assert "This is XeTeX" in log and ".bbl" in log
    assert "There were undefined references" not in log


def test_diff_distinguishes_invalid_request_and_failed_preparation(compiler: Compiler) -> None:
    valid = {"main.tex": SIMPLE_DOC}
    malformed = _diff(compiler, valid, {"other.tex": SIMPLE_DOC})
    assert malformed.status_code == 422
    assert malformed.json()["error"]["details"]["errors"][0]["loc"] == ["body", "to_main"]

    cycle = {"main.tex": r"\input{part}", "part.tex": r"\input{main}"}
    result, files = _result(_diff(compiler, valid, cycle))
    assert result["status"] == "error" and result["stage"] == "latexdiff"
    assert set(files) == {"result.json", "output.log"}

    undefined = {"main.tex": SIMPLE_DOC.replace("Hello", r"New text \undefinedMacro")}
    result, files = _result(_diff(compiler, valid, undefined))
    assert result["status"] == "error" and result["stage"] == "xelatex"
    assert "output.pdf" not in files


def test_diff_respects_includeonly_in_each_snapshot(compiler: Compiler) -> None:
    main = SIMPLE_DOC.replace(
        r"\begin{document}", "\\includeonly{included}\n\\begin{document}"
    ).replace("Hello", "\\include{included}\n\\include{excluded}")
    old = {"main.tex": main, "included.tex": "Before."}
    new = {"main.tex": main, "included.tex": "After."}
    result, files = _result(_diff(compiler, old, new))
    assert result["status"] == "ok", files["output.log"].decode(errors="replace")[-3000:]
    assert files["output.pdf"].startswith(b"%PDF-")
