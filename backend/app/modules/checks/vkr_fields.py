"""Заполнение титула и задания по данным снимка ВКР."""

from collections.abc import Iterator
from decimal import Decimal, localcontext

from app.modules.checks.context import Found, ThesisFields
from app.modules.checks.schemas import CheckId
from app.modules.projects.vkr_schemas import VkrData
from app.modules.templates.meta import one_line


def _missing(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _field(check: CheckId, path: str, message: str) -> Found:
    return Found(check, message, place="fields", field=path)


def title_findings(fields: ThesisFields) -> Iterator[Found]:
    title = fields.data.title
    for key, value, label in (
        ("last_name", fields.last_name, "Фамилия"),
        ("first_name", fields.first_name, "Имя"),
        ("group_name", fields.group_name, "Группа"),
    ):
        if _missing(value):
            yield Found(
                "title-empty", f"Заполните поле «{label}» в профиле.", place="profile", field=key
            )

    for key, value, label in (
        ("topic", title.topic, "Тема"),
        ("direction", title.direction, "Направление"),
        ("department", one_line(title.department or "") or fields.department, "Кафедра"),
        ("supervisor", title.supervisor, "Руководитель"),
    ):
        if _missing(value):
            yield _field("title-empty", f"title.{key}", f"Заполните поле «{label}» в титуле ВКР.")

    for index, person in enumerate(title.consultants):
        for key, value, label in (
            ("full_name", person.full_name, "ФИО"),
            ("section", person.section, "раздел"),
        ):
            if _missing(value):
                yield _field(
                    "vkr-consultant",
                    f"title.consultants[{index}].{key}",
                    f"Укажите {label} консультанта № {index + 1}.",
                )


def assignment_findings(data: VkrData) -> Iterator[Found]:
    assignment = data.assignment
    for key, value, label in (
        ("order_number", assignment.order_number, "Номер приказа"),
        ("order_date", assignment.order_date, "Дата приказа"),
        ("initial_data", assignment.initial_data, "Исходные данные"),
        ("issued_on", assignment.issued_on, "Дата выдачи"),
        ("due_on", assignment.due_on, "Срок сдачи"),
        ("supervisor_workload", assignment.supervisor_workload, "Нагрузка руководителя"),
    ):
        if _missing(value):
            yield _field(
                "vkr-assignment", f"assignment.{key}", f"Заполните поле «{label}» в задании."
            )
    rows = assignment.rows
    if not rows:
        yield _field("vkr-assignment", "assignment.rows", "Добавьте хотя бы один раздел в план.")

    issued, due = assignment.issued_on, assignment.due_on
    dates_ordered = issued is None or due is None or issued <= due
    if not dates_ordered:
        yield _field("vkr-dates", "assignment.due_on", "Срок сдачи раньше даты выдачи задания.")

    percentages: list[Decimal] = []
    for index, row in enumerate(rows):
        path = f"assignment.rows[{index}]"
        for key, value, label in (
            ("question", row.question, "вопрос"),
            ("volume_percent", row.volume_percent, "долю объёма"),
            ("due_date", row.due_date, "срок"),
        ):
            if _missing(value):
                yield _field(
                    "vkr-row", f"{path}.{key}", f"Заполните {label} раздела № {index + 1}."
                )
        if row.volume_percent is not None:
            percentages.append(Decimal(str(row.volume_percent)))
        if dates_ordered and row.due_date is not None:
            if issued is not None and row.due_date < issued:
                yield _field(
                    "vkr-dates",
                    f"{path}.due_date",
                    f"Срок раздела № {index + 1} раньше даты выдачи.",
                )
            elif due is not None and row.due_date > due:
                yield _field(
                    "vkr-dates",
                    f"{path}.due_date",
                    f"Срок раздела № {index + 1} позже срока сдачи.",
                )

    if rows and len(percentages) == len(rows):
        # Точности хватает и для наименьших положительных значений float.
        with localcontext() as context:
            context.prec = 350
            total = sum(percentages, start=Decimal(0))
        if total != 100:
            written = format(total, "f")
            if "." in written:
                written = written.rstrip("0").rstrip(".").replace(".", ",")
            yield _field(
                "vkr-percent", "assignment.rows", f"Сумма долей — {written} %. Должно быть 100 %."
            )
