from dataclasses import replace
from pathlib import Path

import pytest

from app.modules.checks.context import BuildOutcome, Snapshot, ThesisFields
from app.modules.checks.engine import check_project
from app.modules.checks.schemas import CheckFinding
from app.modules.projects.vkr_schemas import VkrData
from app.modules.templates.meta import LIBRARY_META_HOOK

TEMPLATES = Path(__file__).resolve().parents[2] / "templates"
INTRO = (
    "Проблема учёта. Тема актуальна. Степень изученности. Научная значимость. "
    "Целью работы стало исследование. Решены задачи. Объект исследования и предмет работы. "
    "Методы анализа. Практическая значимость. Работа состоит из двух глав."
)


def sample_files(directory: Path) -> dict[str, str]:
    return {
        path.relative_to(directory).as_posix(): path.read_text(encoding="utf-8")
        for path in directory.rglob("*")
        if path.suffix in {".tex", ".bib", ".sty"}
    }


def fields() -> ThesisFields:
    data = VkrData.model_validate(
        {
            "title": {"topic": "Тема", "direction": "Направление", "supervisor": "Руководитель"},
            "assignment": {
                "order_number": "П-1",
                "order_date": "2026-03-01",
                "initial_data": "Данные",
                "issued_on": "2026-03-01",
                "due_on": "2026-04-01",
                "supervisor_workload": "staff",
                "rows": [
                    {"question": "Вопрос А", "volume_percent": 33.3, "due_date": "2026-03-01"},
                    {"question": "Вопрос Б", "volume_percent": 66.7, "due_date": "2026-04-01"},
                ],
            },
        }
    )
    return ThesisFields(data, "Студент", "Иван", "Группа", "Кафедра", True)


def findings(
    files: dict[str, str],
    thesis: ThesisFields | None = None,
    log: bytes | None = None,
) -> list[CheckFinding]:
    snapshot = Snapshot(
        "main.tex", (), files, frozenset(files), (), (), frozenset(), thesis=thesis or fields()
    )
    return check_project(snapshot, [], BuildOutcome("ok", 0, log) if log is not None else None)


@pytest.fixture
def filled() -> dict[str, str]:
    files = sample_files(TEMPLATES / "mtuci-vkr")
    files["sections/abstract.tex"] += "\nКраткое описание решения.\n"
    files["sections/introduction.tex"] += "\n" + INTRO
    files["sections/analysis.tex"] += "\nОписание из вложенного файла: \\input{sections/inner}.\n"
    files["sections/inner.tex"] = (
        "Проверка подходов. \\cite [с. 5] [гл. 1] {a0,a1,a2,a3,a4,a5,a6,a7,a8,a0}"
    )
    files["sections/solution.tex"] += "\n\\subsection{Решение}\nПояснение."
    files["sections/conclusion.tex"] += "\nПодведены итоги."
    files["sections/appendix.tex"] = (
        "\\appendix\n\\section{Данные}\n\\label{app:data}\nДополнение \\cite{library}.\n"
    )
    files["sections/solution.tex"] += "\nПриложение~\\ref{app:data}."
    files["references.bib"] = "\n".join(f"@book{{a{i}, title={{Книга}}}}" for i in range(9))
    files["vkr/library.bib"] = "@book{library, title={Подтверждённый источник}}"
    files["meta.tex"] = LIBRARY_META_HOOK
    return files


def test_stock_structure_and_library(filled: dict[str, str]) -> None:
    result = findings(filled)
    assert not result


def test_template_and_reference_example() -> None:
    blank = sample_files(TEMPLATES / "mtuci-vkr")
    result = findings(blank, replace(fields(), data=VkrData()))
    assert not any(item.check in {"vkr-order", "vkr-chapters", "vkr-intro"} for item in result)
    assert {item.file for item in result if item.check == "section-empty"} == {
        "sections/abstract.tex",
        "sections/introduction.tex",
        "sections/analysis.tex",
        "sections/solution.tex",
        "sections/conclusion.tex",
    }
    assert any(item.field == "assignment.rows" for item in result)
    assert all(item.level == "warning" for item in result)

    example = sample_files(TEMPLATES / "_examples" / "vkr-thesis")
    result = findings(example)
    assert not {item.check for item in result} & {"vkr-order", "vkr-chapters", "vkr-sources"}


@pytest.mark.parametrize("chapter_count", [0, 1, 2, 3, 4, 5])
def test_numbered_chapters(filled: dict[str, str], chapter_count: int) -> None:
    filled["sections/analysis.tex"] = (
        "\\section{Глава}\nТекст.\n" * chapter_count
        + "\\begin{verbatim}\n\\section{Пример}\n\\end{verbatim}\n"
        + "% \\section{Комментарий}\n"
    )
    filled["sections/solution.tex"] = ""
    filled["unused.tex"] = "\\section{Не подключено}\n"
    result = [item for item in findings(filled) if item.check == "vkr-chapters"]
    assert bool(result) == (not 2 <= chapter_count <= 4)
    if result:
        assert result[0].file == "sections/introduction.tex"


@pytest.mark.parametrize("variant", ["missing", "duplicate", "appendix-first", "custom"])
def test_structure_errors(filled: dict[str, str], variant: str) -> None:
    stock = fields()
    if variant == "missing":
        filled["main.tex"] = filled["main.tex"].replace("\\input{sections/conclusion}", "")
    elif variant == "duplicate":
        filled["sections/inner.tex"] += "\n\\section*{ ВВЕДЕНИЕ }\n"
    elif variant == "appendix-first":
        filled["sections/solution.tex"] += "\n\\appendix\n"
    else:
        stock = replace(stock, stock_front=False)
    result = findings(filled, stock)
    assert len([item for item in result if item.check == "vkr-order"]) == 1
    assert not any(item.check == "vkr-chapters" for item in result)


@pytest.mark.parametrize(
    ("phrase", "label"),
    [
        ("Проблема учёта", "проблему"),
        ("Тема актуальна", "актуальность"),
        ("Степень изученности", "степень разработанности"),
        ("Научная значимость", "место в науке и практике"),
        ("Целью работы стало исследование", "цель"),
        ("Решены задачи", "задачи"),
        ("Объект исследования", "объект"),
        ("предмет работы", "предмет"),
        ("Методы анализа", "методику и методологию"),
        ("Практическая значимость", "практическую значимость"),
        ("Работа состоит из двух глав", "структуру работы"),
    ],
)
def test_introduction_ignores_markers_outside_visible_text(
    filled: dict[str, str], phrase: str, label: str
) -> None:
    filled["sections/introduction.tex"] = (
        "\\section*{Введение}\n"
        + INTRO.replace(phrase, "\\textbf{Пояснение}")
        + f"\n% {phrase}\n\\verb|{phrase}|\n\\cite{{{phrase}}}\n"
    )
    result = [item for item in findings(filled) if item.check == "vkr-intro"]
    assert len(result) == 1
    assert f"на {label}." in result[0].message


@pytest.mark.parametrize(
    ("sorting", "print_command", "extra", "need_order", "manual"),
    [
        ("none", "\\printbibliography[heading=none]", "", False, False),
        ("nyt", "\\printbibliography", "", True, False),
        ("none", "", "", True, False),
        ("none", "\\printbibliography", "\\nocite{*}", True, False),
        ("none", "\\printbibliography[type=book]", "", False, True),
        ("none", "\\printbibliography", "\\textcite{a8}", False, True),
    ],
)
def test_biblatex_order_and_unsupported_methods(
    filled: dict[str, str],
    sorting: str,
    print_command: str,
    extra: str,
    need_order: bool,
    manual: bool,
) -> None:
    filled["main.tex"] = (
        filled["main.tex"]
        .replace("sorting=none", f"sorting={sorting}")
        .replace("\\printbibliography[heading=none]", print_command)
    )
    filled["sections/inner.tex"] += "\n" + extra
    result = findings(filled)
    assert any(item.check == "bib-order" for item in result) == need_order
    assert (
        any(item.check == "vkr-sources" and "вручную" in item.message for item in result) == manual
    )


def test_citation_without_library_and_textual_reference(filled: dict[str, str]) -> None:
    filled["sections/appendix.tex"] = filled["sections/appendix.tex"].replace(
        "\\cite{library}", "[9]"
    )
    result = findings(filled)
    assert [item.check for item in result] == ["vkr-sources"]
    assert "9" in result[0].message


def test_final_log_upgrades_the_source_warning_and_deduplicates(filled: dict[str, str]) -> None:
    filled["sections/appendix.tex"] = filled["sections/appendix.tex"].replace("library", "Library")
    draft = [item for item in findings(filled) if item.check == "ref-broken"]
    assert [(item.level, item.file, item.line) for item in draft] == [
        ("warning", "sections/appendix.tex", 4)
    ]
    log = (
        b"LaTeX Warning: Citation 'Library' on page 6 undefined on input line 4.\n"
        b"LaTeX Warning: There were undefined references.\n"
    )
    result = [item for item in findings(filled, log=log) if item.check == "ref-broken"]
    assert [(item.level, item.file, item.line) for item in result] == [
        ("error", "sections/appendix.tex", 4)
    ]


def test_duplicate_label_is_only_a_warning(filled: dict[str, str]) -> None:
    filled["sections/appendix.tex"] += "\n\\label{app:data}\n"
    result = [
        item for item in findings(filled, log=b"?? in literal code") if item.check == "ref-broken"
    ]
    assert [(item.level, item.file) for item in result] == [("warning", "sections/appendix.tex")]


@pytest.mark.parametrize(
    ("percent", "check"), [(66.7, None), (65.7, "vkr-percent"), (None, "vkr-row")]
)
def test_assignment_percentages(
    filled: dict[str, str], percent: float | None, check: str | None
) -> None:
    thesis = fields()
    thesis.data.assignment.rows[1].volume_percent = percent
    result = [
        item.check for item in findings(filled, thesis) if item.check in {"vkr-percent", "vkr-row"}
    ]
    assert result == ([] if check is None else [check])


def test_fields_have_exact_destinations(filled: dict[str, str]) -> None:
    thesis = fields()
    thesis.data.title.topic = "  "
    thesis.data.title.consultants = VkrData.model_validate(
        {"title": {"consultants": [{"full_name": "Иванов"}]}}
    ).title.consultants
    thesis.data.assignment.rows[1].due_date = thesis.data.assignment.due_on.replace(day=2)
    result = findings(filled, replace(thesis, first_name=""))
    assert {(item.check, item.place, item.field) for item in result} == {
        ("title-empty", "profile", "first_name"),
        ("title-empty", "fields", "title.topic"),
        ("vkr-dates", "fields", "assignment.rows[1].due_date"),
        ("vkr-consultant", "fields", "title.consultants[0].section"),
    }


def test_compact_bibtex_and_comments(filled: dict[str, str]) -> None:
    filled["references.bib"] = (
        "% @book{commented, title={По комментарию}}\n"
        "@comment(Служебное: @book{hidden, title={Не источник}})\n"
        '@book(a0, title="Запись (в скобках)") '
        + " ".join(filled["references.bib"].splitlines()[1:])
    )
    filled["sections/inner.tex"] += r"\cite{hidden,commented}"
    result = findings(filled)
    assert [item.check for item in result] == ["ref-broken", "ref-broken"]
    assert "hidden" in result[0].message and "commented" in result[1].message


def test_unreadable_bibliography_requests_manual_check(filled: dict[str, str]) -> None:
    filled["references.bib"] = "@book{missing,"
    result = findings(filled)
    [finding] = result
    assert finding.check == "vkr-sources" and "вручную" in finding.message
