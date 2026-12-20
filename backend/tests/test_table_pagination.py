"""Регрессия переноса последней линии таблицы на границе страницы (#200)."""

import io

import pytest
from pdfminer.high_level import extract_pages
from pdfminer.layout import LTLine, LTRect, LTTextBox

from app.core.config import TEMPLATES_DIR
from app.modules.builds.compiler import CompilerClient
from app.modules.builds.service import pack_project


@pytest.mark.compiler
@pytest.mark.parametrize("rule_count", [1, 2])
async def test_final_table_rules_stay_with_last_row(
    compiler: CompilerClient, rule_count: int
) -> None:
    # Места хватает на всю небольшую таблицу, но longtable дублировал её последнюю
    # линию на следующей странице. Проверяем также двойную границу.
    main = r"""\documentclass{mtuci-report}
\begin{document}
\vspace*{605pt}
\begin{bbttable}{Параметры}{tab:sample}
\begin{tabular}{|l|c|c|}
\hline
Параметр & Значение & Единица \\ \hline
FirstValue & 1 & x \\ \hline
SecondValue & 2 & y \\ \hline
LastValue & 3 & z \\
"""
    main += r"\hline " * rule_count
    main += r"""
\end{tabular}
\end{bbttable}
\section{Выводы}
Текст после таблицы.
\end{document}
"""
    shared_class = (TEMPLATES_DIR / "_shared" / "mtuci-report.cls").read_bytes()
    result = await compiler.compile(
        pack_project([("main.tex", main.encode()), ("mtuci-report.cls", shared_class)]),
        main="main.tex",
        engine="xelatex",
    )
    assert result.status == "ok" and result.pdf is not None, result.log[-4000:]

    final_rules = []
    for page in extract_pages(io.BytesIO(result.pdf)):
        rows = [element for element in page if isinstance(element, LTTextBox)]
        rules = [
            element
            for element in page
            if isinstance(element, (LTLine, LTRect)) and element.width > 80 and element.height < 1
        ]
        if rules:
            # На листе с линиями обязана присутствовать хотя бы одна строка таблицы.
            text = " ".join(row.get_text() for row in rows)
            assert any(
                value in text for value in ("Параметр", "FirstValue", "SecondValue", "LastValue")
            )
        for row in rows:
            if "LastValue" in row.get_text():
                final_rules.extend(rule.y0 for rule in rules if rule.y0 < row.y0)
    assert len(final_rules) == rule_count
