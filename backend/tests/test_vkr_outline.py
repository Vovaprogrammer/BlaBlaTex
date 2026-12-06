"""Карта ВКР и диапазоны из сохранённых исходников."""

from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.projects.service import get_project
from app.modules.projects.tools import read_lines
from app.modules.vkr_outline.index import SourceFile, index_outline
from app.modules.vkr_outline.service import get_outline, load_sources
from tests.helpers import CreateProject


def test_multifile_outline_follows_includes_with_context_and_ranges() -> None:
    texts = {
        "main.tex": r"""% \chapter{Комментарий}
\begin{document}
\input{chapters/z-intro}
\include{chapters/a-method}
\chapter{Заключение}
\end{document}
""",
        "chapters/z-intro.tex": r"""\chapter*{Введение}
Цель работы — проверить алгоритм. Для этого поставлены следующие задачи:
\begin{enumerate}
\item Измерить время.
\item Сравнить результаты.
\end{enumerate}
""",
        "chapters/a-method.tex": r"""\chapter{Метод}
\section[Коротко]{Данные и \texttt{код}}
\input{details/steps}
Текст после подключения.
""",
        "details/steps.tex": r"""\subsection{Подготовка}
Исходные данные обезличены. Их размер фиксирован. Это третье предложение.
\begin{figure}
\caption{Схема обработки}
\end{figure}
\begin{tabular}{c}
Ячейка
\end{tabular}
\subsubsection{Проверка}
\begin{lstlisting}
\section{Листинг}
\end{lstlisting}
\bbtScreenshot{pictures/graph.png}{График измерений}{fig:graph}
\begin{bbttable}{Сводка с \emph{результатами}}{tab:summary}
Ячейка
\end{bbttable}
Проверка завершена.
""",
        "detached.tex": r"\chapter{Не подключено}",
    }
    files = {path: SourceFile(text, i) for i, (path, text) in enumerate(texts.items(), start=1)}
    outline = index_outline("main.tex", files)
    assert not outline.incomplete
    assert [node.title for node in outline.sections] == ["Введение", "Метод", "Заключение"]
    assert outline.introduction.goal == "проверить алгоритм."
    assert outline.introduction.tasks == ["Измерить время.", "Сравнить результаты."]
    chapter = outline.sections[1]
    section = chapter.children[0]
    assert section.title == "Данные и код"
    node = section.children[0]
    assert node.title == "Подготовка"
    assert node.opening_sentences == [
        "Исходные данные обезличены.",
        "Их размер фиксирован.",
    ]
    assert [caption.text for caption in node.captions] == ["Схема обработки"]
    deepest = node.children[0]
    assert deepest.title == "Проверка"
    assert deepest.opening_sentences == ["Проверка завершена.", "Текст после подключения."]
    assert [(caption.kind, caption.text) for caption in deepest.captions] == [
        ("figure", "График измерений"),
        ("table", "Сводка с результатами"),
    ]
    assert [source.path for source in chapter.ranges] == [
        "chapters/a-method.tex",
        "details/steps.tex",
        "chapters/a-method.tex",
    ]
    source = node.heading
    assert (
        read_lines(
            source.path, source.version, texts[source.path], source.start_line, source.end_line
        ).text
        == "1\t\\subsection{Подготовка}"
    )
    assert source.version == files[source.path].version
    assert [node.section_id for node in outline.sections] == [
        node.section_id for node in index_outline("main.tex", files).sections
    ]


def test_sibling_chapter_input_is_outside_previous_chapter_ranges() -> None:
    files = {
        "main.tex": SourceFile(r"\input{first}" + "\n  " + r"\input{second}" + "\n", 1),
        "first.tex": SourceFile(r"\section{Первая}" + "\nТекст первой.\n", 2),
        "second.tex": SourceFile("\n" + r"\section{Вторая}" + "\nТекст второй.\n", 3),
    }
    first, second = index_outline("main.tex", files).sections
    assert (first.heading.path, second.heading.path) == ("first.tex", "second.tex")
    assert [(span.path, span.start_line, span.end_line) for span in first.ranges] == [
        ("first.tex", 1, 2)
    ]
    assert [(span.path, span.start_line, span.end_line) for span in second.ranges] == [
        ("second.tex", 2, 3)
    ]


def test_outline_ignores_include_examples_in_inline_code_and_escaped_commands() -> None:
    main = "\n".join(
        [
            r"\section{Примеры}",
            r"\verb|\input{example}%|",
            r"\verb|\begin{lstlisting}|",
            r"\lstinline[language=TeX]|\include{example}|",
            r"\\input{example}",
            r"\begin{verbatim}\input{example}\end{verbatim}",
            r"\input real.TEX",
            r"\input{final.TEX}",
        ]
    )
    outline = index_outline(
        "main.tex",
        {
            "main.tex": SourceFile(main, 1),
            "example.tex": SourceFile(r"\section{Демонстрация}", 2),
            "real.TEX": SourceFile(r"\section{Настоящий раздел}", 3),
            "final.TEX": SourceFile(r"\section{Финал}", 4),
        },
    )
    assert [section.title for section in outline.sections] == [
        "Примеры",
        "Настоящий раздел",
        "Финал",
    ]
    assert not outline.incomplete


def test_draft_with_tasks_and_empty_goal() -> None:
    outline = index_outline(
        "thesis.tex",
        {
            "thesis.tex": SourceFile(
                "\\chapter*{Введение}\nЦель работы:\nЗадачи:\n\\begin{enumerate}\n"
                "\\item Проверить главу.\n\\end{enumerate}\n",
                1,
            )
        },
    )
    assert outline.introduction.goal is None
    assert outline.introduction.tasks == ["Проверить главу."]


def test_incomplete_includes_keep_readable_sections() -> None:
    files = {
        "main.tex": SourceFile(r"\section{Раздел}\input{missing}\input{part}", 1),
        "part.tex": SourceFile(r"\subsection{Часть}\input{main}\subsection{Незакрытый", 2),
    }
    outline = index_outline("main.tex", files)
    assert outline.incomplete
    assert outline.sections[0].children[0].title == "Часть"
    assert len(outline.sections[0].children) == 1
    assert index_outline("deleted.tex", {}).sections == []


async def test_outline_for_saved_draft_updates_after_write(
    create_project: CreateProject,
    user_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid = (await create_project("test-vkr"))["id"]
    project = await get_project(db_session, UUID(pid))
    assert project is not None
    original = await get_outline(db_session, project)
    assert original.sections[0].title == "Введение"
    assert (await user_client.get(f"/api/v1/projects/{pid}/builds/latest")).status_code == 404

    path = f"/api/v1/projects/{pid}/files/chapters/intro.tex"
    response = await user_client.get(path)
    updated = await user_client.put(
        path,
        headers={"If-Match": response.headers["etag"], "Content-Type": "text/plain"},
        content="Первая строка.\n\\chapter{Обновлённое введение}\nТекст.\n".encode(),
    )
    assert updated.status_code == 200, updated.text
    outline = await get_outline(db_session, project)
    assert outline.source_revision != original.source_revision
    assert outline.sections[0].title == "Обновлённое введение"
    assert outline.sections[0].heading.start_line == 2
    assert outline.sections[0].heading.version == updated.json()["version"]

    for path in ("connected.TEX", "unreferenced.tex"):
        created = await user_client.put(
            f"/api/v1/projects/{pid}/files/{path}",
            content=r"\chapter{Подключённая глава}",
            headers={"If-None-Match": "*", "Content-Type": "text/plain"},
        )
        assert created.status_code == 200 or created.status_code == 201, created.text
    updated_main = await user_client.get(f"/api/v1/projects/{pid}/files/thesis.tex")
    changed = await user_client.put(
        f"/api/v1/projects/{pid}/files/thesis.tex",
        content="\\begin{document}\n\\input connected.TEX\n\\end{document}\n",
        headers={"If-Match": updated_main.headers["etag"], "Content-Type": "text/plain"},
    )
    assert changed.status_code == 200, changed.text
    snapshot = await load_sources(db_session, project)
    assert set(snapshot.files) == {"thesis.tex", "connected.TEX"}
    assert snapshot.index().sections[0].heading.path == "connected.TEX"

    monkeypatch.setattr(
        "app.modules.vkr_outline.service._MAX_SOURCE_BYTES",
        len(snapshot.files["thesis.tex"].content.encode()),
    )
    bounded = await load_sources(db_session, project)
    assert set(bounded.files) == {"thesis.tex"}
    assert bounded.index().incomplete
