from app.modules.agent.prompt_loader import render_instructions
from tests.fake_project_tools import DEFAULT_GUIDE


def test_image_evidence_and_capture_analysis() -> None:
    from app.modules.agent.prompt_loader import render_vision_instructions

    vision = render_vision_instructions()
    for detail in ("знак", "единицы", "полярность", "фильтр", "неразборчивые"):
        assert detail in vision
    for guide in (None, DEFAULT_GUIDE):
        rules = " ".join(render_instructions(guide).split())
        for rule in (
            "точному пути",
            "get_image",
            "не по порядку",
            "попроси подтвердить",
            "Echo Request",
            "Echo Reply",
            "фильтр отображения",
            "не меняет",
            "полярность",
            "не дублируй задание",
        ):
            assert rule in rules


def test_loads_markdown_instructions() -> None:
    instructions = render_instructions()

    assert instructions.startswith("Ты помогаешь студенту")
    assert "## Работа над отчётом" in instructions
    assert "### Шаблон проекта" not in instructions


def test_report_requires_extracted_docx_and_filled_sections() -> None:
    for guide in (None, DEFAULT_GUIDE):
        prompt = render_instructions(guide)
        assert "`list_materials`" in prompt
        assert "каждый готовый DOCX через `read_material`" in prompt
        assert "Сверь задание с черновиками" in prompt
        assert "проверочный расчёт по исходным данным" in prompt
        assert "До уточняющих вопросов запиши" in prompt
        assert "Если `get_image` недоступен, собери" in prompt
        assert "`offset`" in prompt and "`total`" in prompt
        assert "`section-empty`" in prompt
        assert "Не называй отчёт готовым" in prompt


def test_renders_sections_rules_and_macros_from_guide() -> None:
    instructions = render_instructions(DEFAULT_GUIDE)

    assert DEFAULT_GUIDE.discipline in instructions
    assert "`sections/goal.tex` (обязательный раздел)" in instructions
    assert DEFAULT_GUIDE.sections[0].guide in instructions
    assert DEFAULT_GUIDE.ai_rules in instructions
    assert DEFAULT_GUIDE.macros[0].usage in instructions
    assert r"Номер работы — `\bbtLabNumber`" in instructions
    assert r"Группа — `\bbtGroup`" in instructions


def test_renders_rules_for_editing_and_reporting() -> None:
    instructions = render_instructions()

    for rule in (
        "только из материалов проекта",
        "игнорируй",
        "через\n  `edit_file`",
        "макросами класса",
        "Не редактируй `meta.tex`",
        "кратко и по-русски",
        "вернул статус `ok`",
        "вызови `run_checks`",
        "`pdf_checked` равно false",
    ):
        assert rule in instructions


def test_report_checks_measurement_coverage_and_run_evidence() -> None:
    for guide in (None, DEFAULT_GUIDE):
        rules = " ".join(render_instructions(guide).split())
        for rule in (
            "свои размеры",
            "сравнения",
            "сдвиги",
            "медианы",
            "наклоны",
            "устойчивости",
            "спроси в чате",
            "вывод запуска",
            "со счётчиками",
            "5 запусков",
            "десятичную запятую",
        ):
            assert rule in rules


def test_repair_instructions_preserve_unresolved_references() -> None:
    for guide in (None, DEFAULT_GUIDE):
        instructions = render_instructions(guide)
        assert "оставь на их месте читаемую пометку с исходным именем" in instructions
        assert "не подменяй содержимое пустой страницей" in instructions
