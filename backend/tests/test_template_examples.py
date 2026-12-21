"""Эталонные отчёты templates/_examples/ (T2.3): проверки бэкенда не находят в них ни ошибок,
ни предупреждений, а настоящий компилятор собирает их без вылезаний за поле.

Эталон — проект целиком, как его видят проверки: файлы отчёта, meta.tex из meta.sample.tex и
материалы из materials/. Сборка — с пометкой compiler: uv run pytest -m compiler.
"""

import io
import re

import pytest
from pdfminer.high_level import extract_pages, extract_text
from pdfminer.layout import LTFigure, LTTextBox

from app.core.config import TEMPLATES_DIR
from app.modules.builds.compiler import CompilerClient
from app.modules.builds.log_parser import parse_log
from app.modules.builds.service import pack_project
from app.modules.checks.context import BuildOutcome, MaterialSource, SectionSpec, Snapshot
from app.modules.checks.engine import check_project
from app.modules.checks.schemas import CheckFinding, CheckId
from app.modules.projects.paths import is_text_file_type
from app.modules.templates.registry import load_templates
from tests.template_sources import sample_meta_problems

EXAMPLES_DIR = TEMPLATES_DIR / "_examples"
EXAMPLES = sorted(path.name for path in EXAMPLES_DIR.iterdir() if path.is_dir())
TEMPLATES = load_templates(TEMPLATES_DIR)
MANIFEST = TEMPLATES["mtuci-lab"].manifest
THESIS_MANIFEST = TEMPLATES["mtuci-vkr"].manifest
THESIS_EXAMPLE = "vkr-thesis"
PDF_CHECKS: frozenset[CheckId] = frozenset({"build-failed", "text-overflow", "missing-glyph"})
SOURCE_CHECKS = frozenset(MANIFEST.checks) - PDF_CHECKS

# Числа, которые отчёт посчитал из материалов: отношения, сравнения, пересчёт единиц.
# number-not-in-materials их в материалах не находит — предупреждение ожидаемое, решает
# студент (docs/checks.md). Список полный: новое число в эталоне без записи здесь — падение.
DERIVED_NUMBERS: dict[str, set[str]] = {
    "lab-algorithms": {"3,8", "4,5", "368"},
    "lab-circuit": {"482"},
    "lab-logic": set(),
    "lab-network": set(),
    "lab-sql": set(),
}

_DEFINITION = re.compile(r"^\\def\\bbt[A-Za-z]+\{(.*)\}\s*$", re.MULTILINE)
_NUMBERS = re.compile(r"^Чисел (.+?) нет в ваших материалах")


def example_files(name: str) -> dict[str, bytes]:
    """Все файлы эталона, как в проекте: meta.sample.tex становится meta.tex."""
    root = EXAMPLES_DIR / name
    files = {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }
    files["meta.tex"] = files.pop("meta.sample.tex")
    return files


def example_snapshot(name: str) -> Snapshot:
    files = example_files(name)
    texts = {
        path: data.decode("utf-8").replace("\r\n", "\n")
        for path, data in files.items()
        if is_text_file_type(path)
    }
    materials = tuple(
        MaterialSource(path, "ready", texts.get(path, ""), None)
        for path in files
        if path.startswith("materials/")
    )
    return Snapshot(
        main_file=MANIFEST.main,
        sections=tuple(
            SectionSpec(section.title, section.file, section.required)
            for section in MANIFEST.sections
        ),
        texts=texts,
        files=frozenset(files),
        materials=materials,
        values=tuple(_DEFINITION.findall(texts["meta.tex"])),
        field_keys=frozenset(field.key for field in MANIFEST.fields),
    )


def derived_numbers(findings: list[CheckFinding]) -> set[str]:
    numbers: set[str] = set()
    for finding in findings:
        match = _NUMBERS.match(finding.message)
        assert match is not None, finding.message
        numbers.update(match[1].split("; "))
    return numbers


def test_examples_exist() -> None:
    assert EXAMPLES == sorted([*DERIVED_NUMBERS, THESIS_EXAMPLE])


@pytest.mark.parametrize("name", sorted(DERIVED_NUMBERS))
def test_example_follows_template(name: str) -> None:
    # Эталон — проект из mtuci-lab: тот же main.tex, файлы всех разделов, в том числе
    # необязательных, и макросы meta.tex. Правка шаблона без правки эталонов — падение,
    # а не тихое расхождение.
    files = example_files(name)
    assert files[MANIFEST.main] == (TEMPLATES_DIR / "mtuci-lab" / MANIFEST.main).read_bytes()
    assert {section.file for section in MANIFEST.sections} <= set(files)
    sample = files["meta.tex"].decode("utf-8")
    assert sample_meta_problems(f"_examples/{name}/meta.sample.tex", MANIFEST, sample) == []


@pytest.mark.parametrize("name", sorted(DERIVED_NUMBERS))
def test_example_passes_source_checks(name: str) -> None:
    found = check_project(example_snapshot(name), set(SOURCE_CHECKS), None)

    numbers = [f for f in found if f.check == "number-not-in-materials"]
    other = [(f.check, f.file, f.line, f.message) for f in found if f not in numbers]
    assert other == []
    assert derived_numbers(numbers) == DERIVED_NUMBERS[name]


@pytest.mark.compiler
@pytest.mark.parametrize("name", sorted(DERIVED_NUMBERS))
async def test_example_builds_without_overflow(compiler: CompilerClient, name: str) -> None:
    files = example_files(name)
    archive = pack_project(sorted(files.items()))

    result = await compiler.compile(archive, main=MANIFEST.main, engine=MANIFEST.engine)

    project = example_snapshot(name)
    log = parse_log(result.log, project.texts, MANIFEST.engine)
    errors = len([error for error in log.errors if error.severity == "error"])
    found = check_project(project, set(PDF_CHECKS), BuildOutcome(result.status, errors, result.log))
    assert result.status == "ok"
    # text-overflow ловит и абзацы, и таблицы, и формулы шире поля.
    assert [(f.check, f.file, f.line, f.message) for f in found] == []


@pytest.mark.compiler
async def test_screenshot_after_table_stays_inside_page(compiler: CompilerClient) -> None:
    # Первый рисунок занимает верх следующего листа. Таблица не должна вернуть
    # его место в расчёт свободной высоты для второго рисунка (#201).
    source = r"""\documentclass{mtuci-report}
\begin{document}
\vspace*{0.85\textheight}
Предшествующий текст.
\bbtScreenshot{schema.png}{Первый рисунок}{fig:first}
\newpage
Вводный абзац перед таблицей.
\begin{bbttable}{Параметры}{tab:example}
\begin{tabular}{|l|c|c|}
\hline
Устройство & Адрес & Маска \\ \hline
Первое & 1 & 10 \\ \hline
Второе & 2 & 20 \\ \hline
\end{tabular}
\end{bbttable}
\noindent Пояснение к таблице.\par
\noindent Ещё одна строка пояснения.\par
\noindent Последняя строка пояснения.\par
\bbtScreenshot{schema.png}{Второй рисунок}{fig:second}
\subsection{Последующий раздел}
Текст после второго рисунка должен быть полностью виден.
\end{document}
"""
    image = (TEMPLATES_DIR / "_class-test" / "materials" / "schema.png").read_bytes()
    shared_class = (TEMPLATES_DIR / "_shared" / "mtuci-report.cls").read_bytes()
    archive = pack_project(
        [("main.tex", source.encode()), ("schema.png", image), ("mtuci-report.cls", shared_class)]
    )
    result = await compiler.compile(archive, main="main.tex", engine="xelatex")
    assert result.status == "ok" and result.pdf is not None, result.log[-4000:]

    pages = list(extract_pages(io.BytesIO(result.pdf)))
    figures = [element for page in pages for element in page if isinstance(element, LTFigure)]
    assert len(figures) == 2
    assert all(70 <= figure.y0 < figure.y1 <= 786 for figure in figures)
    for label in ("Первый рисунок", "Второй рисунок", "Последующий раздел"):
        [box] = [
            element
            for page in pages
            for element in page
            if isinstance(element, LTTextBox) and label in element.get_text()
        ]
        assert box.y0 >= 70, label


def test_examples_are_not_templates() -> None:
    # Папки на _ реестр пропускает: эталоны с картинками не копируются в проекты студентов.
    assert EXAMPLES_DIR.name.startswith("_")
    assert not set(EXAMPLES) & set(load_templates(TEMPLATES_DIR))


def test_thesis_example_follows_template() -> None:
    files = example_files(THESIS_EXAMPLE)
    assert {section.file for section in THESIS_MANIFEST.sections} <= set(files)
    root = TEMPLATES_DIR / THESIS_MANIFEST.slug
    frontmatter = (root / "vkr").glob("*.tex")
    for path in [root / THESIS_MANIFEST.main, root / "vkr-layout.sty", *frontmatter]:
        name = path.relative_to(root).as_posix()
        assert files[name].decode().splitlines() == path.read_text(encoding="utf-8").splitlines()
    sample = files["meta.tex"].decode("utf-8")
    assert (
        sample_meta_problems(f"_examples/{THESIS_EXAMPLE}/meta.sample.tex", THESIS_MANIFEST, sample)
        == []
    )


@pytest.mark.compiler
async def test_thesis_example_builds_gost_bibliography(compiler: CompilerClient) -> None:
    files = example_files(THESIS_EXAMPLE)
    archive = pack_project(sorted(files.items()))
    result = await compiler.compile(
        archive, main=THESIS_MANIFEST.main, engine=THESIS_MANIFEST.engine
    )
    assert result.status == "ok" and result.pdf is not None, result.log[-8000:]

    texts = {path: data.decode("utf-8") for path, data in files.items() if is_text_file_type(path)}
    log = parse_log(result.log, texts, THESIS_MANIFEST.engine)
    assert not [error for error in log.errors if error.severity == "error"]
    warnings = re.findall(
        rb"Overfull \\[hv]box[^\n]*|Missing character[^\n]*|undefined references", result.log
    )
    assert warnings == []

    pages = [" ".join(page.split()) for page in extract_text(io.BytesIO(result.pdf)).split("\f")]
    assert "Рисунок 2.1" in " ".join(pages)
    assert "Таблица 2.1" in " ".join(pages)
    assert "(2.1)" in " ".join(pages)
    assert any(page.startswith("Приложение А Пример входного сообщения") for page in pages)
    assert any("[1," in page and "[2]" in page and "[5]" in page for page in pages)
    start = next(i for i, page in enumerate(pages) if page.startswith("СПИСОК ИСПОЛЬЗОВАННЫХ"))
    end = next(i for i, page in enumerate(pages) if page.startswith("Приложение А"))
    sources = " ".join(pages[start:end])
    assert re.findall(r"RFC\s+(\d+)", sources) == [
        "9110",
        "3986",
        "8259",
        "3339",
        "9562",
        "9457",
        "9111",
        "8785",
        "8446",
        "9112",
    ]
