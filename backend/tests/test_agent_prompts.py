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
        assert "DOCX через `read_material`" in prompt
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
    assert "Не вызывай\n`get_template_guide` повторно" in instructions
    assert "для запроса нужны другие данные руководства" in instructions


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
        "Вызови `run_checks`",
        "`pdf_checked` равно false",
        "не перечитывай весь отчёт и все материалы без необходимости",
        "необходимые для раздела",
        "До правок прочитай существующие файлы нужных разделов",
        "Не запрашивай повторно уже видимый текст",
        "независимые чтения объединяй в один ответ",
        "Передай независимые записи разделов одним набором\nвызовов",
        "По подтверждённому плану приложение само собирает PDF после разделов",
        "Для вставки готового листинга",
        "только ради ссылок не нужна",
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


def test_lab_code_file_example_uses_path_as_first_required_argument() -> None:
    lab = DEFAULT_GUIDE.model_copy(update={"slug": "mtuci-lab"})
    example = (
        r"\bbtCodeFile[Python, lines=35-51]{materials/example.py}{Фрагмент программы}{lst:example}"
    )
    assert example in render_instructions(lab)
    assert example not in render_instructions()


def test_lab_guidance_uses_supported_graph_and_math_syntax() -> None:
    lab = DEFAULT_GUIDE.model_copy(update={"slug": "mtuci-lab"})
    instructions = render_instructions(lab)
    assert r"\bbtScreenshot[0.8\linewidth]{materials/plot.png}{График}{fig:plot}" in instructions
    assert r"В формулах пиши `\geq` и `\leq`" in instructions
