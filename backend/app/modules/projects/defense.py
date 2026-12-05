"""Каркас защиты из существующих файлов и данных ВКР."""

from collections.abc import Mapping
from pathlib import PurePosixPath

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import request_error
from app.core.events import EventPublisher
from app.modules.projects import service
from app.modules.projects.history import Writer
from app.modules.projects.models import File, Project
from app.modules.projects.paths import (
    DEFENSE_PATHS,
    HANDOUT_PATH,
    SLIDE_CONTENT_PATH,
    SLIDES_PATH,
    SPEECH_PATH,
)
from app.modules.projects.schemas import DefenseInit, DefenseMaterials
from app.modules.templates.meta import escape_latex, one_line
from app.modules.templates.registry import META_FILE, Registry

_PROJECT_SECTIONS = frozenset(
    {
        "abstract",
        "appendices",
        "appendix",
        "bibliography",
        "conclusion",
        "intro",
        "introduction",
        "references",
        "toc",
    }
)
_IMAGE_MIMES = frozenset({"image/png", "image/jpeg"})
_PRESENTATION_TEMPLATE = "beamer-mtuci"
_MAIN_TEX = r"""\usepackage{fontspec}
\setsansfont{Liberation Sans}
\input{meta}
\begin{document}
\input{defense/slides-content.tex}
\end{document}
"""
_SLIDES_TEX = r"\documentclass[aspectratio=169]{beamer}" + "\n" + _MAIN_TEX
_HANDOUT_TEX = (
    r"""\documentclass[handout,aspectratio=169]{beamer}
\usepackage{pgfpages}
\pgfpagesuselayout{2 on 1}[a4paper,border shrink=5mm]
"""
    + _MAIN_TEX
)
_TITLE_FRAME = r"""\ifx\bbtVkrTopic\empty
  \title{Выпускная квалификационная работа}
\else
  \title{\bbtVkrTopic}
  \subtitle{Выпускная квалификационная работа}
\fi
\author{\bbtFullName\ifx\bbtGroup\empty\else\ifx\bbtFullName\empty\else\\\fi Группа \bbtGroup\fi}
\institute{\bbtVkrDepartment}
\date{\bbtCity, \bbtYear}
\begin{frame}[plain]
  \titlepage
\end{frame}
"""
_GOAL_FRAME = r"""\newcommand{\bbtDefenseQuestion}[3]{#1\par}
\begin{frame}[allowframebreaks]{Цель и задачи}
  Укажите цель работы.
  \medskip
  \par Вопросы задания
  \bbtVkrAssignmentRows{\bbtDefenseQuestion}
\end{frame}
"""


async def initialize(
    session: AsyncSession,
    project: Project,
    events: EventPublisher,
    templates: Registry,
    options: DefenseInit,
) -> DefenseMaterials:
    """Создаёт редактируемые исходники после явного запроса владельца."""
    service.require_vkr(project)
    await service.lock_project_for_metadata(session, project)
    files = {file.path: file for file in await service.list_files(session, project.id)}
    paths = DefenseMaterials(
        slides=SLIDES_PATH,
        handout=HANDOUT_PATH,
        slide_content=SLIDE_CONTENT_PATH,
        speech=SPEECH_PATH,
    )
    if all(
        path in files and files[path].kind == "text" and files[path].role == "source"
        for path in DEFENSE_PATHS
    ):
        return paths

    template = templates.get(project.template_slug)
    sections = template.manifest.sections if template is not None else []
    labels = {section.file: section.title for section in sections}
    defaults = [
        section.file
        for section in sections
        if section.id not in _PROJECT_SECTIONS and _is_chapter(files.get(section.file))
    ]
    if not defaults:
        defaults = [
            path
            for path, file in files.items()
            if path.startswith("chapters/")
            and PurePosixPath(path).stem not in _PROJECT_SECTIONS
            and _is_chapter(file)
        ]
    chapter_paths = defaults if options.chapter_paths is None else options.chapter_paths
    chapters = _chapter_titles(files, labels, chapter_paths)
    figures = _figures(files, options.figure_paths)
    slide_content, speech = _content(chapters, figures)
    presentation = templates.get(_PRESENTATION_TEMPLATE)
    layouts = presentation.files if presentation else {}
    await service.create_missing_source_files(
        session,
        Writer(events, "template", project.owner_id),
        project.id,
        {
            paths.slides: layouts.get(SLIDES_PATH, _SLIDES_TEX),
            paths.handout: layouts.get(HANDOUT_PATH, _HANDOUT_TEX),
            paths.slide_content: slide_content,
            paths.speech: speech,
        },
    )
    return paths


def _is_chapter(file: File | None) -> bool:
    return (
        file is not None
        and file.kind == "text"
        and file.path.endswith(".tex")
        and file.path not in DEFENSE_PATHS
        and file.path != META_FILE
    )


def _chapter_titles(
    files: Mapping[str, File], labels: Mapping[str, str], paths: list[str]
) -> list[str]:
    titles = []
    for index, path in enumerate(paths):
        if not _is_chapter(files.get(path)):
            raise request_error(
                ["body", "chapter_paths", index], "Выберите исходник главы в проекте"
            )
        titles.append(one_line(labels.get(path, PurePosixPath(path).stem.replace("_", " "))))
    return titles


def _figures(files: Mapping[str, File], paths: list[str]) -> list[str]:
    for index, path in enumerate(paths):
        file = files.get(path)
        if (
            file is None
            or file.kind != "binary"
            or not (
                file.mime in _IMAGE_MIMES
                or (file.mime == "application/pdf" and file.role == "source")
            )
        ):
            raise request_error(
                ["body", "figure_paths", index], "Выберите рисунок PNG, JPEG или PDF из исходников"
            )
    return paths


def _frame(title: str, body: str) -> str:
    return rf"\begin{{frame}}{{{escape_latex(title)}}}" + "\n" + body + "\n\\end{frame}\n"


def _content(chapters: list[str], figures: list[str]) -> tuple[str, str]:
    frames = [_TITLE_FRAME, _GOAL_FRAME]
    titles = ["Титульный слайд", "Цель и задачи"]
    for title in chapters:
        titles.append(title)
        frames.append(_frame(title, "Укажите основные результаты главы."))
    for number, path in enumerate(figures, start=1):
        title = f"Иллюстрация {number}"
        titles.append(title)
        image = (
            rf"\includegraphics[width=\linewidth,height=.74\textheight,keepaspectratio]{{{path}}}"
        )
        frames.append(_frame(title, "\\centering\n" + image))
    titles.append("Выводы")
    frames.append(_frame("Выводы", "Запишите выводы по задачам работы."))
    speech = "# Доклад\n" + "".join(f"\n## {title}\n\nВремя: …\n\nТезисы:\n" for title in titles)
    return "\n".join(frames), speech
