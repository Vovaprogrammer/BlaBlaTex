from app.modules.agent.prompt_loader import render_plan_instructions


def test_plan_tracks_data_groups_and_missing_output() -> None:
    rules = " ".join(render_plan_instructions().split())
    assert "группы данных" in rules and "счётчики" in rules
    assert "в note" in rules and "вывод запуска" in rules
    assert "исходный код" in rules


def test_plan_prompt_describes_evidence_and_missing_data() -> None:
    prompt = render_plan_instructions()
    assert "вывод" in prompt
    assert "Не выдумывай" in prompt
    assert "section_id" in prompt
    assert "2000" in prompt


def test_plan_distinguishes_practice_from_examples() -> None:
    prompt = render_plan_instructions()
    assert "пример из методички" in prompt
    assert "исходный файл" in prompt
    assert "уточнение студента" in prompt
