import asyncio
from uuid import uuid4

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.modules.agent.contract import RunRequest
from app.modules.agent.tools import register_tools
from app.modules.checks.schemas import CheckResult
from app.modules.projects.tools import ToolContext, ToolError, ToolErrorCode
from tests.fake_project_tools import FakeProjectTools, build_ok
from tests.fake_run_events import FakeRunEvents


async def test_project_tools_are_bound_and_report_errors() -> None:
    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        assert {tool.name for tool in info.function_tools} == {
            "list_files",
            "read_file",
            "search",
            "write_file",
            "edit_file",
            "delete_file",
            "compile",
            "run_checks",
            "list_materials",
            "read_material",
            "get_image",
            "get_template_guide",
            "get_profile",
        }
        if len(messages) == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "edit_file", {"path": "main.tex", "old": "старый", "new": "новый"}, "edit"
                    ),
                    ToolCallPart("compile", {}, "compile"),
                    ToolCallPart("read_file", {"path": "missing.tex"}, "missing"),
                ]
            )
        returned = {
            p.tool_call_id: p.content for p in messages[-1].parts if isinstance(p, ToolReturnPart)
        }
        assert returned["missing"] == events.events[-1].data["summary"]
        return ModelResponse(parts=[TextPart("Отчёт собран.")])

    tools = FakeProjectTools({"main.tex": "старый"}, builds=[build_ok()])
    events = FakeRunEvents()
    request = RunRequest(
        uuid4(), [], ToolContext(uuid4(), uuid4(), "ai", None), tools, events, asyncio.Event(), 1000
    )
    agent = Agent(FunctionModel(model), deps_type=RunRequest)
    register_tools(agent)

    assert (await agent.run("Собери отчёт", deps=request)).output == "Отчёт собран."
    assert (await tools.read_file("main.tex")).text == "1\tновый"
    assert events.types == ["run.tool_call", "run.tool_result"] * 3
    assert [event.data["call_id"] for event in events.events] == [
        "edit",
        "edit",
        "compile",
        "compile",
        "missing",
        "missing",
    ]
    assert [event.data["ok"] for event in events.events[1::2]] == [True, True, False]


@pytest.mark.parametrize("outcome", ["findings", "pending", "error"])
async def test_run_checks_returns_result_and_events(outcome: str) -> None:
    class ChecksTools(FakeProjectTools):
        async def run_checks(self) -> CheckResult:
            if outcome == "error":
                raise ToolError(ToolErrorCode.INTERNAL, "Проверка недоступна.")
            result = await super().run_checks()
            if outcome == "pending":
                result.pdf_checked = False
            return result

    tools = ChecksTools(
        {"main.tex": "\\input{sections/goal.tex}", "sections/goal.tex": "\\section{Цель}\nTODO\n"},
        checks=["placeholder"],
    )
    events = FakeRunEvents()
    request = RunRequest(
        uuid4(), [], ToolContext(uuid4(), uuid4(), "ai", None), tools, events, asyncio.Event(), 1000
    )

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart("run_checks", {}, "checks")])
        result = next(p.content for p in messages[-1].parts if isinstance(p, ToolReturnPart))
        if outcome == "error":
            assert result == "Проверка недоступна."
        else:
            assert isinstance(result, CheckResult)
            assert result.pdf_checked is (outcome == "findings")
            assert len(result.findings) == 1
            assert result.findings[0].check == "placeholder"
        return ModelResponse(parts=[TextPart("Проверка завершена.")])

    agent = Agent(FunctionModel(model), deps_type=RunRequest)
    register_tools(agent)
    await agent.run("Проверь отчёт", deps=request)

    assert events.types == ["run.tool_call", "run.tool_result"]
    assert events.events[-1].data["ok"] is (outcome != "error")


async def test_missing_tool_call_metadata_is_an_explicit_error() -> None:
    from pydantic_ai import RunContext
    from pydantic_ai.models.test import TestModel as PydanticTestModel
    from pydantic_ai.usage import RunUsage

    from app.modules.agent.tools import _call

    tools = FakeProjectTools()
    request = RunRequest(
        uuid4(),
        [],
        ToolContext(uuid4(), uuid4(), "ai", None),
        tools,
        FakeRunEvents(),
        asyncio.Event(),
        1000,
    )
    ctx = RunContext(deps=request, model=PydanticTestModel(), usage=RunUsage())
    with pytest.raises(RuntimeError, match="идентификатор вызова"):
        await _call(ctx, tools.list_files, "Список файлов")


async def test_extra_arguments_and_ctx_are_ignored_without_losing_validation() -> None:
    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        step = sum(isinstance(m, ModelResponse) for m in messages)
        if step == 0:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "read_file", {"path": "main.tex", "ctx": "мусор", "extra": 1}, "read"
                    ),
                    ToolCallPart("list_files", {"ctx": "мусор", "extra": 1}, "list"),
                    ToolCallPart("read_file", {"start_line": 1, "ctx": "мусор"}, "bad"),
                ]
            )
        parts = messages[-1].parts
        assert {p.tool_call_id for p in parts if isinstance(p, ToolReturnPart)} == {
            "read",
            "list",
            "bad",
        }
        assert any(
            isinstance(p, ToolReturnPart) and p.tool_call_id == "bad" and p.outcome == "retried"
            for p in parts
        )
        return ModelResponse(parts=[TextPart("Готово")])

    tools = FakeProjectTools({"main.tex": "текст"})
    events = FakeRunEvents()
    request = RunRequest(
        uuid4(),
        [],
        ToolContext(uuid4(), uuid4(), "ai", None),
        tools,
        events,
        asyncio.Event(),
        1000,
    )
    agent = Agent(FunctionModel(model), deps_type=RunRequest)
    register_tools(agent)
    assert (await agent.run("Открой", deps=request)).output == "Готово"
    assert [event.data["call_id"] for event in events.events] == ["read", "read", "list", "list"]


async def test_compile_once_per_batch_until_mutation() -> None:
    tools = FakeProjectTools({"main.tex": "a"})
    deps = RunRequest(
        uuid4(),
        [],
        ToolContext(uuid4(), uuid4(), "ai", None),
        tools,
        FakeRunEvents(),
        asyncio.Event(),
        5000,
    )

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart("compile", {}, "first"),
                    ToolCallPart("compile", {}, "again"),
                    ToolCallPart("edit_file", {"path": "main.tex", "old": "a", "new": "b"}, "edit"),
                    ToolCallPart("compile", {}, "after"),
                ]
            )
        if len(messages) == 3:
            returned = [p.content for p in messages[-1].parts if isinstance(p, ToolReturnPart)]
            assert returned[0] == returned[1]
            return ModelResponse(parts=[ToolCallPart("compile", {}, "next")])
        return ModelResponse(parts=[TextPart("Готово")])

    agent = Agent(FunctionModel(model), deps_type=RunRequest)
    register_tools(agent)
    await agent.run("Собери", deps=deps)
    assert tools.calls.count("compile") == 3
