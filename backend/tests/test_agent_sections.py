import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel
from pydantic_ai.usage import RequestUsage

from app.core.config import Settings
from app.modules.agent import runner, vision
from app.modules.agent.contract import HistoryMessage, RunRequest
from app.modules.agent.section_materials import SectionMaterials
from app.modules.checks import service as checks_service
from app.modules.checks.context import Snapshot
from app.modules.plans.schemas import PlanSection, ReportPlan
from app.modules.projects.tools import BuildResult, ProjectTools, ToolContext, ToolError
from app.modules.templates.schemas import TemplateSection
from tests.fake_project_tools import (
    DEFAULT_GUIDE,
    FakeMaterial,
    FakeProjectTools,
    build_error,
    build_ok,
    latex_error,
)
from tests.fake_run_events import FakeRunEvents


@pytest.fixture(autouse=True)
def safe_runner_settings(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    monkeypatch.setattr(runner, "get_settings", lambda: settings)


def make_tools(
    *,
    builds: list[BuildResult] | None = None,
    real_checks: bool = False,
    materials: dict[str, FakeMaterial] | None = None,
) -> FakeProjectTools:
    guide = DEFAULT_GUIDE.model_copy(
        update={
            "sections": [
                TemplateSection(
                    id=key, title=key, file=f"sections/{key}.tex", required=True, guide="Тест"
                )
                for key in ("one", "two", "three")
            ]
        }
    )
    files = {
        "main.tex": "".join(f"\\input{{sections/{key}}}\n" for key in ("one", "two", "three")),
        **{
            f"sections/{key}.tex": f"\\section{{{key}}}\nИсходный текст.\n"
            for key in ("one", "two", "three")
        },
    }
    return FakeProjectTools(
        files=files,
        materials=materials,
        builds=builds or [build_ok()],
        guide=guide,
        checks={"section-empty"} if real_checks else (),
    )


def make_request(tools: FakeProjectTools, *sections: str) -> RunRequest:
    return RunRequest(
        uuid4(),
        [HistoryMessage(role="user", text="Напиши отчёт")],
        ToolContext(uuid4(), uuid4(), "ai", None),
        tools,
        FakeRunEvents(),
        asyncio.Event(),
        50000,
        plan=ReportPlan(
            sections=[
                PlanSection(section_id=key, title=key, materials=[], note=f"Заметка {key}")
                for key in sections
            ],
            unassigned=[],
        ),
    )


def prompt_text(messages: list[ModelMessage]) -> str:
    return " ".join(
        str(part.content)
        for message in messages
        if isinstance(message, ModelRequest)
        for part in message.parts
        if isinstance(part, UserPromptPart)
    )


async def writing_stream(
    messages: list[ModelMessage],
    info: AgentInfo,
) -> AsyncIterator[str | DeltaToolCalls]:
    prompt = prompt_text(messages)
    if any(isinstance(message, ModelResponse) for message in messages):
        yield "Готово."
    elif "Диагностика в JSON" in prompt:
        yield {
            0: DeltaToolCall(
                "edit_file",
                json.dumps(
                    {
                        "path": "sections/one.tex",
                        "old": "body one",
                        "new": "fixed one",
                    }
                ),
                tool_call_id="fix",
            )
        }
    else:
        section = next(key for key in ("one", "two", "three") if f'"section_id": "{key}"' in prompt)
        yield {
            0: DeltaToolCall(
                "write_file",
                json.dumps(
                    {
                        "path": f"sections/{section}.tex",
                        "content": f"body {section}",
                    }
                ),
                tool_call_id=f"write-{section}",
            )
        }


async def test_sections_are_written_compiled_and_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    tools = make_tools()
    request = make_request(tools, "one", "two")
    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=writing_stream)
    )
    result = await runner.run_agent(request)
    assert result.status == "done"
    assert tools.content("sections/one.tex") == "body one"
    assert tools.content("sections/two.tex") == "body two"
    assert tools.calls.count("compile") == 3
    assert tools.calls.count("run_checks") == 1
    assert tools.calls.index("run_checks") > max(
        i for i, call in enumerate(tools.calls) if call == "compile"
    )
    assert "Проверки:" in result.text and result.text == request.events.text


async def test_confirmed_scope_reaches_only_its_section(monkeypatch: pytest.MonkeyPatch) -> None:
    sql, guide = "materials/work.sql", "materials/guide.txt"
    source = "CREATE TABLE student_marks (id INT);"
    example = "Пример: CREATE TABLE shop (id INT);"
    tools = make_tools(
        materials={
            sql: FakeMaterial(content=source, text=source),
            guide: FakeMaterial(content=example, text=example),
        }
    )
    request = make_request(tools, "one", "two")
    assert request.plan
    task, other = request.plan.sections
    task.materials = [guide, sql]
    task.note = "Практика по student_marks. Магазины только для примера."
    other.materials = [guide]
    prompts: list[str] = []

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | DeltaToolCalls]:
        replies = {
            part.tool_call_id: part.content
            for part in messages[-1].parts
            if isinstance(part, ToolReturnPart)
        }
        if not replies:
            prompts.append(prompt_text(messages))
            yield {
                i: DeltaToolCall("read_material", json.dumps({"path": path}), tool_call_id=path)
                for i, path in enumerate((guide, sql))
            }
            return
        assert replies[guide].text == example
        if len(prompts) == 1:
            assert replies[sql].text == source
        else:
            assert isinstance(replies[sql], str) and source not in replies[sql]
        yield "Сверка завершена."

    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=stream)
    )
    result = await runner.run_agent(request)
    assert result.status == "done"
    first, second = prompts
    instructions, data = first.split("Данные раздела в JSON: ")
    section = json.loads(data)
    assert section["note"] == task.note
    assert section["materials"] == [guide, sql]
    assert task.note not in second and sql not in second
    assert "note" in instructions and "пример" in instructions
    assert "имена таблиц" in instructions and "уточни" in instructions
    assert "повторный эксперимент" in instructions


async def test_vision_cost_accumulates_across_sections(monkeypatch: pytest.MonkeyPatch) -> None:
    path = "materials/test-result.png"
    data = await asyncio.to_thread(
        (Path(__file__).parents[2] / "templates/_examples/lab-logic" / path).read_bytes
    )
    tools = make_tools(materials={path: FakeMaterial(content=data)})
    request = make_request(tools, "one", "two")
    assert request.plan
    for section in request.plan.sections:
        section.materials.append(path)

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | DeltaToolCalls]:
        if any(isinstance(message, ModelResponse) for message in messages):
            yield "Готово."
        else:
            yield {0: DeltaToolCall("get_image", json.dumps({"path": path}), tool_call_id="img")}

    def image(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[TextPart("Описание")],
            provider_url="https://vision.test",
            usage=RequestUsage(input_tokens=100, output_tokens=50),
        )

    rates = SimpleNamespace(name="image", input_price=Decimal(2), output_price=Decimal(4))
    provider = SimpleNamespace(base_url="https://vision.test", models={"vision": rates})
    settings = SimpleNamespace(
        llm_default_provider="local", llm_fallback_provider=None, llm_providers={"local": provider}
    )
    monkeypatch.setattr(vision, "get_settings", lambda: settings)
    monkeypatch.setattr(vision, "get_model", lambda role, key: FunctionModel(image))
    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=stream)
    )
    result = await runner.run_agent(request)
    assert result.status == "done"
    assert tools.calls.count("get_image") == 2
    assert result.usage.cost == Decimal("0.0008")


async def test_model_claim_without_section_change_has_honest_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def no_write(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        yield "Готово."

    tools = make_tools()
    request = make_request(tools, "one")
    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=no_write)
    )
    result = await runner.run_agent(request)
    assert result.status == "done"
    assert "Полнота отчёта и соответствие материалам автоматически не подтверждены" in result.text
    assert tools.calls.count("compile") == 2 and "run_checks" in tools.calls


async def test_rerun_can_leave_existing_section_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    tools = make_tools()
    await tools.write_file("sections/one.tex", "body one")
    request = make_request(tools, "one")

    async def no_change(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        yield "Раздел оставлен без изменений."

    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=no_change)
    )
    result = await runner.run_agent(request)
    assert result.status == "done"
    assert tools.content("sections/one.tex") == "body one"
    assert "автоматически не подтверждены" in result.text


async def test_required_section_checked_even_when_checks_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools = make_tools()
    await tools.write_file("sections/one.tex", "\\section{one}\n% нет содержания\n")
    assert (await tools.run_checks()).errors_count == 0
    request = make_request(tools, "one")

    async def no_write(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        yield "Материалов недостаточно."

    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=no_write)
    )
    result = await runner.run_agent(request)
    assert result.status == "failed" and "sections/one.tex" in result.text
    assert "Проверки обнаружили ошибки" in (result.error or "")


async def test_empty_required_section_fails_with_location(monkeypatch: pytest.MonkeyPatch) -> None:
    tools = make_tools(real_checks=True)
    tools._guide.sections[1].required = False
    tools._guide.sections[2].required = False
    await tools.write_file("main.tex", "\\input{sections/one}\n")
    await tools.write_file("sections/one.tex", "\\section{one}\n% нет содержания\n")
    request = make_request(tools, "one")

    async def no_write(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        yield "Недостаточно материалов."

    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=no_write)
    )
    result = await runner.run_agent(request)
    assert result.status == "failed"
    assert "sections/one.tex" in result.text and "one" in result.text
    assert "Ошибки проверки" in result.text and "Проверки обнаружили ошибки" in (result.error or "")


async def test_real_checks_allow_populated_required_and_empty_optional(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools = make_tools(real_checks=True)
    tools._guide.sections[1].required = False
    tools._guide.sections[2].required = False
    await tools.write_file("main.tex", "\\input{sections/one}\n")
    await tools.write_file("sections/one.tex", "\\section{one}\nГотовый текст.\n")
    request = make_request(tools, "one", "two")

    async def no_write(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        yield "Изменения не требуются."

    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=no_write)
    )
    result = await runner.run_agent(request)
    assert result.status == "done" and "автоматически не подтверждены" in result.text


async def test_service_forces_required_rule_on_one_snapshot_without_changing_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools = make_tools()
    tools._main_file = "saved-main.tex"
    tools._guide.main_file = "new-main.tex"
    await tools.write_file(
        "saved-main.tex", "".join(f"\\input{{sections/{key}}}\n" for key in ("one", "two", "three"))
    )
    await tools.write_file("sections/one.tex", "\\section{one}\n% пусто\n")
    calls = 0

    async def fake_snapshot(*args: object) -> SimpleNamespace:
        nonlocal calls
        calls += 1
        return SimpleNamespace(snapshot=tools._snapshot(), checks=[])

    monkeypatch.setattr(checks_service, "_snapshot", fake_snapshot)
    ordinary = await checks_service.run_checks(
        None,
        None,
        None,
        uuid4(),
        compiler=None,
        enqueue=None,
        wait_s=0,
    )
    assert calls == 1 and ordinary.errors_count == 0
    report = await checks_service.run_checks(
        None,
        None,
        None,
        uuid4(),
        compiler=None,
        enqueue=None,
        wait_s=0,
        require_sections=True,
    )
    assert calls == 2 and any(
        f.check == "section-empty" and f.file == "sections/one.tex" for f in report.findings
    )


@pytest.mark.parametrize("configured_checks", [False, True])
async def test_public_project_tools_fallback_reports_incomplete_required_checks(
    monkeypatch: pytest.MonkeyPatch,
    configured_checks: bool,
) -> None:
    tools = make_tools(real_checks=configured_checks)
    await tools.write_file("sections/one.tex", "\\section{one}\n% нет содержания\n")

    class PublicOnly:
        def __getattr__(self, name: str) -> Any:
            # Динамическая делегация воспроизводит адаптер только с публичным протоколом.
            if name == "run_report_checks":
                raise AttributeError(name)
            return getattr(tools, name)

    request = replace(make_request(tools, "one"), tools=cast(ProjectTools, PublicOnly()))

    async def no_write(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        yield "Недостаточно материалов."

    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=no_write)
    )
    result = await runner.run_agent(request)
    assert "Проверка обязательных разделов не гарантирована" in result.text
    assert tools.calls.count("run_checks") == 1
    if configured_checks:
        assert result.status == "failed" and "sections/one.tex" in result.text
    else:
        assert result.status == "done" and "автоматически не подтверждены" in result.text


async def test_report_checks_use_saved_main_and_one_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools = make_tools()
    tools._main_file = "old-main.tex"
    tools._guide.main_file = "new-main.tex"
    await tools.write_file(
        "old-main.tex", "".join(f"\\input{{sections/{key}}}\n" for key in ("one", "two", "three"))
    )
    request = make_request(tools, "one")
    count = 0
    original_snapshot = tools._snapshot

    def counted_snapshot() -> Snapshot:
        nonlocal count
        count += 1
        return original_snapshot()

    async def no_write(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        yield "Изменения не требуются."

    monkeypatch.setattr(tools, "_snapshot", counted_snapshot)
    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=no_write)
    )
    result = await runner.run_agent(request)
    assert result.status == "done" and count == 1
    assert "list_files" not in tools.calls and "read_file" not in tools.calls


async def test_optional_section_without_materials_may_stay_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools = make_tools()
    tools._guide.sections[0].required = False
    tools._guide.sections[0].guide = "Необязательный; без оснований не заполнять."
    await tools.delete_file("sections/one.tex")
    request = make_request(tools, "one")
    assert request.plan is not None
    request.plan.sections[0].note = ""

    def unexpected_model(*args: object) -> None:
        pytest.fail("Пустой необязательный раздел не требует запроса к модели")

    monkeypatch.setattr(runner, "get_model", unexpected_model)
    result = await runner.run_agent(request)
    assert result.status == "done" and "write_file" not in tools.calls
    assert tools.calls.count("compile") == 1
    assert "автоматически не подтверждены" in result.text


async def test_required_section_without_materials_is_not_fabricated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools = make_tools()
    request = make_request(tools, "one")

    async def missing_materials(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str]:
        yield "Не хватает исходных материалов для раздела."

    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=missing_materials)
    )
    result = await runner.run_agent(request)
    assert result.status == "done" and "write_file" not in tools.calls
    assert "Не хватает исходных материалов" in result.text
    assert "автоматически не подтверждены" in result.text


async def test_failed_build_repair_rebuild_and_final_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools = make_tools(builds=[build_error(latex_error("synthetic")), build_ok()])
    request = make_request(tools, "one")
    prompts: list[str] = []

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | DeltaToolCalls]:
        prompts.append(prompt_text(messages))
        async for part in writing_stream(messages, info):
            yield part

    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=stream)
    )
    result = await runner.run_agent(request)
    assert result.status == "done" and tools.content("sections/one.tex") == "fixed one"
    assert any("synthetic" in prompt and "Диагностика" in prompt for prompt in prompts)
    assert tools.calls.count("compile") == 3 and tools.calls.count("run_checks") == 1
    assert tools.calls.index("run_checks") > max(
        i for i, call in enumerate(tools.calls) if call == "compile"
    )


async def test_model_fix_invalidates_stale_build_diagnostic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools = make_tools(builds=[build_error(latex_error("stale")), build_ok()])
    request = make_request(tools, "one")
    prompts: list[str] = []

    async def stream(
        messages: list[ModelMessage],
        info: AgentInfo,
    ) -> AsyncIterator[str | DeltaToolCalls]:
        prompts.append(prompt_text(messages))
        step = sum(isinstance(message, ModelResponse) for message in messages)
        if step == 0:
            yield {
                0: DeltaToolCall(
                    "write_file",
                    json.dumps({"path": "sections/one.tex", "content": "body one"}),
                    tool_call_id="write",
                ),
                1: DeltaToolCall("compile", "{}", tool_call_id="compile"),
            }
        elif step == 1:
            yield {
                0: DeltaToolCall(
                    "edit_file",
                    json.dumps({"path": "sections/one.tex", "old": "body one", "new": "fixed one"}),
                    tool_call_id="fix",
                )
            }
        else:
            yield "Исправлено."

    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=stream)
    )
    result = await runner.run_agent(request)
    assert result.status == "done" and tools.content("sections/one.tex") == "fixed one"
    assert not any("Диагностика в JSON" in prompt for prompt in prompts)
    builds = [i for i, call in enumerate(tools.calls) if call == "compile"]
    assert len(builds) == 3 and builds[0] < tools.calls.index("edit_file") < builds[1]


async def test_model_failed_build_is_repaired_before_required_rebuild(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools = make_tools(builds=[build_error(latex_error("model error")), build_ok()])
    request = make_request(tools, "one")
    prompts: list[str] = []

    async def stream(
        messages: list[ModelMessage],
        info: AgentInfo,
    ) -> AsyncIterator[str | DeltaToolCalls]:
        prompt = prompt_text(messages)
        prompts.append(prompt)
        if "Диагностика в JSON" not in prompt and not any(
            isinstance(message, ModelResponse) for message in messages
        ):
            yield {
                0: DeltaToolCall(
                    "write_file",
                    json.dumps(
                        {
                            "path": "sections/one.tex",
                            "content": "body one",
                        }
                    ),
                    tool_call_id="write",
                ),
                1: DeltaToolCall("compile", "{}", tool_call_id="model-build"),
            }
        else:
            async for part in writing_stream(messages, info):
                yield part

    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=stream)
    )
    result = await runner.run_agent(request)
    assert result.status == "done" and tools.content("sections/one.tex") == "fixed one"
    assert any("model error" in prompt and "Диагностика" in prompt for prompt in prompts)
    builds = [i for i, call in enumerate(tools.calls) if call == "compile"]
    assert len(builds) == 3 and builds[0] < tools.calls.index("edit_file") < builds[1]


async def test_final_build_repair_still_runs_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    tools = make_tools(builds=[build_ok(), build_error(latex_error("final")), build_ok()])
    request = make_request(tools, "one")
    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=writing_stream)
    )
    result = await runner.run_agent(request)
    assert result.status == "done" and tools.content("sections/one.tex") == "fixed one"
    assert tools.calls.count("compile") == 3 and tools.calls.count("run_checks") == 1
    assert tools.calls.index("run_checks") > max(
        i for i, call in enumerate(tools.calls) if call == "compile"
    )


async def test_timeout_stops_without_repair_or_second_build(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools = make_tools(builds=[build_error(status="timeout")])
    request = make_request(tools, "one")
    prompts: list[str] = []

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | DeltaToolCalls]:
        prompts.append(prompt_text(messages))
        async for part in writing_stream(messages, info):
            yield part

    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=stream)
    )
    result = await runner.run_agent(request)
    assert result.status == "failed" and "ещё выполняется" in (result.error or "")
    assert tools.calls.count("compile") == 1 and "run_checks" not in tools.calls
    assert not any("Диагностика в JSON" in prompt for prompt in prompts)


async def test_repeated_error_stops_before_third_build(monkeypatch: pytest.MonkeyPatch) -> None:
    tools = make_tools(builds=[build_error(latex_error("same"))])
    request = make_request(tools, "one")
    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=writing_stream)
    )
    result = await runner.run_agent(request)
    assert result.status == "failed" and "Та же ошибка повторилась" in (result.error or "")
    assert tools.calls.count("compile") == 2


async def test_request_budget_is_shared_across_sections(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
) -> None:
    calls = 0

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | DeltaToolCalls]:
        nonlocal calls
        calls += 1
        async for part in writing_stream(messages, info):
            yield part

    cfg = SimpleNamespace(
        agent_run_max_requests=2,
        llm_default_provider=settings.llm_default_provider,
        llm_fallback_provider=settings.llm_fallback_provider,
        llm_providers=settings.llm_providers,
    )
    monkeypatch.setattr(runner, "get_settings", lambda: cfg)
    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=stream)
    )
    result = await runner.run_agent(make_request(make_tools(), "one", "two"))
    assert (result.status, result.error) == ("failed", runner.REQUEST_LIMIT_ERROR)
    assert calls == 2 and result.usage.tokens_in > 0


async def test_cancel_before_section_skips_calls() -> None:
    tools = make_tools()
    request = make_request(tools, "one")
    request.cancel.set()
    result = await runner.run_agent(request)
    assert result.status == "cancelled" and not tools.calls


async def test_cancel_during_required_compile(monkeypatch: pytest.MonkeyPatch) -> None:
    entered = asyncio.Event()

    class SlowTools(FakeProjectTools):
        async def compile(self) -> BuildResult:
            entered.set()
            await asyncio.Event().wait()
            return build_ok()

    tools = SlowTools(guide=make_tools()._guide)
    request = make_request(tools, "one")
    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=writing_stream)
    )
    async with asyncio.timeout(2):
        task = asyncio.create_task(runner.run_agent(request))
        await entered.wait()
        request.cancel.set()
        assert (await task).status == "cancelled"
    assert "run_checks" not in tools.calls


@pytest.mark.parametrize("basic_search", [False, True])
@pytest.mark.parametrize(("limit", "lines"), [(50, 1), (2, 3)])
async def test_section_search_limits_only_visible_hits(
    limit: int, lines: int, basic_search: bool
) -> None:
    source = "sections/progress.tex"
    hidden = "materials/hidden.txt"
    tools = FakeProjectTools(
        files={source: "needle\n" * lines},
        materials={hidden: FakeMaterial(content="needle\n" * 50)},
    )
    assert [hit.path for hit in await tools.search("needle", limit)] == [hidden] * limit

    project = cast(ProjectTools, SimpleNamespace(search=tools.search)) if basic_search else tools
    hits = await SectionMaterials(project, []).search("needle", limit)
    assert [(hit.path, hit.line) for hit in hits] == [
        (source, line) for line in range(1, min(lines, limit) + 1)
    ]


async def test_material_scope_and_chunks() -> None:
    text = "a" * 20000 + "сравнения: 57; QuickSort"
    tools = FakeProjectTools(
        materials={
            "materials/one.txt": FakeMaterial(content=text, text=text),
            "materials/two.txt": FakeMaterial(content="secret", text="secret"),
        }
    )
    scoped = SectionMaterials(tools, ["materials/one.txt"])
    first = await scoped.read_material("materials/one.txt", 0, 100000)
    second = await scoped.read_material("materials/one.txt", len(first.text))
    assert len(first.text) == 20000 and first.total == len(text)
    assert second.text == "сравнения: 57; QuickSort"
    assert [item.path for item in await scoped.list_materials()] == ["materials/one.txt"]
    assert "materials/two.txt" not in [item.path for item in await scoped.list_files()]
    assert not await scoped.search("secret")
    with pytest.raises(ToolError):
        await scoped.read_material("materials/two.txt")
    with pytest.raises(ToolError):
        await scoped.read_file("materials/two.txt")
    with pytest.raises(ToolError):
        await scoped.get_image("materials/two.txt")


async def test_section_reads_measurements_across_pages_and_requests_missing_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic_ai.messages import ToolReturnPart

    path = "materials/results.json"
    classes = ("sorted", "random", "reverse")
    measurements = {
        "time": {
            "insertion": {key: [[500, 0.001]] for key in classes},
            "quick": {key: [[3000, 0.002]] for key in classes},
        },
        "counters": {"insertion": {key: [[500, 499, 0]] for key in classes}},
    }
    text = json.dumps(measurements).replace('"quick"', " " * 20000 + '"quick"')
    tools = make_tools(materials={path: FakeMaterial(content=text, text=text)})
    request = make_request(tools, "one")
    assert request.plan
    request.plan.sections[0].materials = [path]
    chunks: list[str] = []
    question = "Пришлите вывод запуска с порядком меток для проверки устойчивости."

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | DeltaToolCalls]:
        assert info.instructions and "спроси в чате" in info.instructions
        offset = 0
        for part in messages[-1].parts:
            if isinstance(part, ToolReturnPart):
                page = part.content
                chunks.append(page.text)
                offset = page.offset + len(page.text)
                if offset == page.total:
                    yield question
                    return
        args = json.dumps({"path": path, "offset": offset})
        yield {0: DeltaToolCall("read_material", args, tool_call_id=f"read-{offset}")}

    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=stream)
    )
    result = await runner.run_agent(request)
    assert len(chunks) == 2 and json.loads("".join(chunks)) == measurements
    assert question in result.text and question in request.events.text
    assert "write_file" not in tools.calls and "edit_file" not in tools.calls
