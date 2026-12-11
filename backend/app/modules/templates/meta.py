"""meta.tex проекта (architecture.md 9.6): макросы \\bbt... из профиля и полей проекта.

Файлы шаблона — чистый LaTeX: данные студента и проекта попадают в отчёт только через
эти макросы. Макросы задаются через \\def: так meta.tex работает и когда класс уже объявил
их значения по умолчанию через \\providecommand, и когда не объявлял.
"""

import unicodedata
from collections.abc import Iterable
from datetime import date
from decimal import Decimal

from app.modules.profiles.models import Profile
from app.modules.projects.vkr_schemas import VkrData
from app.modules.templates.manifest import DISCIPLINE_KEY, TemplateManifest, macro_suffix

# Город на титульном листе (9.6); в профиле его нет.
DEFAULT_CITY = "Москва"
# Год сборки, а не создания проекта: ВКР, начатая осенью, защищается уже в следующем году.
YEAR = "\\the\\year"
HEADER = (
    "% Создаётся автоматически из профиля и полей проекта. Не редактируйте: изменения пропадут."
)

LIBRARY_BIB_PATH = "vkr/library.bib"
_PREVIOUS_LIBRARY_META_HOOK = (
    rf"\ifdefined\addbibresource\IfFileExists{{{LIBRARY_BIB_PATH}}}"
    rf"{{\addbibresource{{{LIBRARY_BIB_PATH}}}}}{{}}\fi"
)
# Для других классов ресурс подключается из meta.tex только в преамбуле. При начале
# документа LaTeX заменяет команды, помеченные \@onlypreamble, на \@notprerr.
LIBRARY_META_HOOK = (
    r"\ifdefined\addbibresource"
    r"\expandafter\ifx\csname @notprerr\endcsname\addbibresource\else"
    r"\ifdefined\bbtVkrLibraryLoaded\else"
    rf"\IfFileExists{{{LIBRARY_BIB_PATH}}}"
    rf"{{\addbibresource{{{LIBRARY_BIB_PATH}}}\global\let\bbtVkrLibraryLoaded\relax}}{{}}"
    r"\fi\fi\fi"
)


def with_library_hook(meta: str) -> str:
    """Обновляет подключение библиографии, сохраняя остальные данные проекта."""
    if LIBRARY_META_HOOK in meta:
        return meta
    meta = meta.replace(_PREVIOUS_LIBRARY_META_HOOK + "\n", "")
    return meta.rstrip() + "\n" + LIBRARY_META_HOOK + "\n"


# Спецсимволы TeX из 9.6 и их запись текстом. Один проход translate: замены не задевают
# друг друга (обратная косая из \& не экранируется повторно).
_ESCAPES = str.maketrans(
    {
        "\\": "\\textbackslash{}",
        "&": "\\&",
        "%": "\\%",
        "$": "\\$",
        "#": "\\#",
        "_": "\\_",
        "{": "\\{",
        "}": "\\}",
        "~": "\\textasciitilde{}",
        "^": "\\textasciicircum{}",
    }
)


def escape_latex(text: str) -> str:
    """Текст для подстановки в TeX: спецсимволы экранированы.

    Переводы строк приводятся к \\n (пустая строка в тексте — новый абзац), прочие
    управляющие символы, кроме табуляции, убираются: TeX на них ругается.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(char for char in text if char in "\n\t" or unicodedata.category(char) != "Cc")
    return text.translate(_ESCAPES)


def one_line(text: str) -> str:
    """Текст в одну строку: переводы строк и лишние пробелы — один пробел."""
    return " ".join(text.split())


def _line(text: str) -> str:
    """Значение в одну строку, экранированное.

    Пустая строка дала бы \\par, а на титульном листе макрос может стоять там, где абзац —
    ошибка, например в \\MakeUppercase. Несколько абзацев бывают только у полей type: text.
    """
    return escape_latex(one_line(text))


def discipline_text(manifest: TemplateManifest, fields: dict[str, str | int]) -> str:
    """Дисциплина для \\bbtDiscipline, ещё не экранированная (9.6): из шаблона, а если там
    её нет — из поля discipline проекта. Всегда в одну строку: она стоит на титуле, даже
    если поле type: text. Нет дисциплины — пустая строка.

    Тот же текст агент получает в get_template_guide — титул и агент не расходятся.
    """
    if manifest.discipline is not None:
        return one_line(manifest.discipline)
    # Макрос даёт только поле из манифеста: старое значение без поля в meta.tex не попадает.
    value = fields.get(DISCIPLINE_KEY) if manifest.discipline_from_field else None
    return "" if value is None else one_line(str(value))


def _short_name(profile: Profile) -> str:
    """«Фамилия И. О.»; между частями неразрывный пробел ~, чтобы инициалы не отрывались."""
    initials = [
        escape_latex(name.strip()[0]) + "."
        for name in (profile.first_name, profile.middle_name)
        if name.strip()
    ]
    parts = [_line(profile.last_name)] if profile.last_name.strip() else []
    return "~".join(parts + initials)


def _vkr_text(value: str | date | None, *, multiline: bool = False) -> str:
    if isinstance(value, date):
        return f"{value.day:02}.{value.month:02}.{value.year:04}"
    if multiline:
        return escape_latex((value or "").strip())
    return _line(value or "")


def _vkr_percent(value: float | None) -> str:
    if value is None:
        return ""
    return format(Decimal(str(value or 0)).normalize(), "f")


def _vkr_rows(name: str, rows: Iterable[tuple[str, ...]]) -> str:
    # Комментарии убирают пробелы между вызовами и позволяют держать каждую строку отдельно.
    calls = ("#1" + "".join(f"{{{cell}}}" for cell in row) + "%" for row in rows)
    return "\n".join([f"\\def\\bbt{name}#1{{%", *calls, "}"])


def _vkr_meta(profile: Profile, vkr: VkrData) -> list[str]:
    title = vkr.title.model_dump(exclude={"consultants"})
    title["department"] = one_line(vkr.title.department or "") or profile.department
    assignment = vkr.assignment.model_dump(exclude={"rows", "supervisor_workload"})
    workload = {"staff": "штатная", "hourly": "почасовая"}
    assignment["supervisor_workload"] = workload.get(vkr.assignment.supervisor_workload or "")
    return [
        *(
            f"\\def\\bbtVkr{macro_suffix(key)}{{{_vkr_text(value)}}}"
            for key, value in title.items()
        ),
        *(
            f"\\def\\bbtVkrAssignment{macro_suffix(key)}{{{_vkr_text(value, multiline=True)}}}"
            for key, value in assignment.items()
        ),
        _vkr_rows(
            "VkrAssignmentRows",
            (
                (_vkr_text(row.question), _vkr_percent(row.volume_percent), _vkr_text(row.due_date))
                for row in vkr.assignment.rows
            ),
        ),
        _vkr_rows(
            "VkrConsultantRows",
            (
                (_vkr_text(person.full_name), _vkr_text(person.section))
                for person in vkr.title.consultants
            ),
        ),
    ]


def render_meta(
    profile: Profile,
    manifest: TemplateManifest,
    fields: dict[str, str | int],
    vkr: VkrData | None = None,
) -> str:
    """Текст meta.tex: макросы профиля, шаблона и каждого поля шаблона.

    Поле без значения даёт пустой макрос: \\input{meta} не падает на неопределённом.
    Поле discipline (шаблон без дисциплины, 9.5) не даёт второй \\def\\bbtDiscipline:
    его значение уже в discipline_text.
    """
    names = (profile.last_name, profile.first_name, profile.middle_name)
    macros = {
        "LastName": _line(profile.last_name),
        "FirstName": _line(profile.first_name),
        "MiddleName": _line(profile.middle_name),
        "ShortName": _short_name(profile),
        "FullName": _line(" ".join(names)),
        "Group": _line(profile.group_name),
        "Faculty": _line(profile.faculty),
        "Department": _line(profile.department),
        "Discipline": escape_latex(discipline_text(manifest, fields)),
        "Year": YEAR,
        "City": DEFAULT_CITY,
    }
    for field in manifest.fields:
        if field.key == DISCIPLINE_KEY:
            continue
        value = fields.get(field.key)
        if value is None:
            text = ""
        elif field.type == "text":
            text = escape_latex(str(value).strip())
        else:
            text = _line(str(value))
        macros[macro_suffix(field.key)] = text
    lines = [HEADER, *(f"\\def\\bbt{name}{{{value}}}" for name, value in macros.items())]
    if vkr is not None or manifest.kind == "vkr":
        lines.extend(_vkr_meta(profile, vkr or VkrData()))
        lines.append(LIBRARY_META_HOOK)
    return "\n".join(lines) + "\n"
