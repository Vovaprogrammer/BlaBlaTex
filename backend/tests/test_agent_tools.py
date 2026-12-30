import asyncio
from uuid import uuid4

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.modules.agent.contract import RunRequest
from app.modules.agent.section_materials import SectionMaterials
from app.modules.agent.tools import register_tools
from app.modules.checks.schemas import CheckResult
from app.modules.projects.tools import (
    DEFAULT_MATERIAL_LIMIT,
    MaterialText,
    ToolContext,
    ToolError,
    ToolErrorCode,
)
from tests.fake_project_tools import FakeMaterial, FakeProjectTools, build_ok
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


async def test_docx_uses_extracted_text_and_can_continue_by_character() -> None:
    path = "materials/методичка/Задание.DOCX"
    text = "Я" * DEFAULT_MATERIAL_LIMIT + "1234h + 4321h"
    tools = FakeProjectTools(materials={path: FakeMaterial(content=b"binary", text=text)})
    events = FakeRunEvents()
    request = RunRequest(
        uuid4(),
        [],
        ToolContext(uuid4(), uuid4(), "ai", None),
        SectionMaterials(tools, [path]),
        events,
        asyncio.Event(),
        100_000,
    )

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart("read_file", {"path": path}, "docx")])
        reply = messages[-1].parts[0]
        assert isinstance(reply, ToolReturnPart)
        page = reply.content
        assert isinstance(page, MaterialText) and page.total == len(text)
        assert page.text == text[page.offset : page.offset + DEFAULT_MATERIAL_LIMIT]
        if reply.tool_call_id == "docx":
            assert page.offset == 0
            return ModelResponse(
                parts=[
                    ToolCallPart("read_material", {"path": path, "offset": len(page.text)}, "next")
                ]
            )
        assert page.offset == DEFAULT_MATERIAL_LIMIT
        return ModelResponse(parts=[TextPart("Прочитано")])

    agent = Agent(FunctionModel(model), deps_type=RunRequest)
    register_tools(agent)
    await agent.run("Сделай отчёт", deps=request)
    assert tools.calls == ["read_material", "read_material"]
    assert events.events[0].data["tool"] == "read_file"
    assert all(e.data["ok"] for e in events.events[1::2])
    assert "1234h" not in repr(events.events)


async def test_docx_preserves_scope_status_and_range_errors() -> None:
    tools = FakeProjectTools(
        materials={
            "materials/private.docx": FakeMaterial(content=b"binary", text="restricted"),
            "materials/wait.docx": FakeMaterial(content=b"binary", status="pending"),
            "materials/broken.docx": FakeMaterial(content=b"binary", status="failed"),
        }
    )
    events = FakeRunEvents()
    allowed = ["materials/wait.docx", "materials/broken.docx", "materials/missing.docx"]
    request = RunRequest(
        uuid4(),
        [],
        ToolContext(uuid4(), uuid4(), "ai", None),
        SectionMaterials(tools, allowed),
        events,
        asyncio.Event(),
        10000,
    )

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart("read_file", {"path": "materials/private.docx"}, "private"),
                    ToolCallPart("read_file", {"path": allowed[0]}, "pending"),
                    ToolCallPart("read_file", {"path": allowed[1]}, "failed"),
                    ToolCallPart("read_file", {"path": allowed[2]}, "missing"),
                    ToolCallPart("read_file", {"path": allowed[0], "start_line": 2}, "start"),
                    ToolCallPart("read_file", {"path": allowed[0], "end_line": 3}, "end"),
                ]
            )
        results = {
            p.tool_call_id: p.content for p in messages[-1].parts if isinstance(p, ToolReturnPart)
        }
        assert "не назначен" in results["private"] and "restricted" not in repr(results)
        assert "извлекается" in results["pending"]
        assert "извлечь не удалось" in results["failed"]
        assert "не найден" in results["missing"]
        for key in ("start", "end"):
            assert "read_material" in results[key] and "offset" in results[key]
        return ModelResponse(parts=[TextPart("Нужны уточнения")])

    agent = Agent(FunctionModel(model), deps_type=RunRequest)
    register_tools(agent)
    await agent.run("Прочитай задание", deps=request)
    assert tools.calls == ["read_material"] * 3
    assert [e.data["ok"] for e in events.events if e.type == "run.tool_result"] == [False] * 6


async def test_empty_sections_are_visible_after_successful_check() -> None:
    tools = FakeProjectTools(
        {"main.tex": r"\input{sections/goal.tex}", "sections/goal.tex": r"\section{Цель}"},
        checks=["section-empty"],
    )
    events = FakeRunEvents()
    request = RunRequest(
        uuid4(), [], ToolContext(uuid4(), uuid4(), "ai", None), tools, events, asyncio.Event(), 1000
    )

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart("run_checks", {})])
        result = messages[-1].parts[0]
        assert isinstance(result, ToolReturnPart) and isinstance(result.content, CheckResult)
        assert result.content.errors_count == 2
        return ModelResponse(parts=[TextPart("Отчёт ещё не заполнен")])

    agent = Agent(FunctionModel(model), deps_type=RunRequest)
    register_tools(agent)
    await agent.run("Проверь отчёт", deps=request)
    assert events.events[-1].data["ok"] is True
    assert "обязательных разделов: 2" in events.events[-1].data["summary"]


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


async def test_image_descriptions_keep_path_and_sign_after_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic_ai import BinaryContent
    from pydantic_ai.messages import UserPromptPart

    from app.modules.agent import vision
    from tests.fake_project_tools import FakeMaterial

    paths = [f"materials/{name}.png" for name in ("a", "b", "c", "d")]
    tools = FakeProjectTools(
        materials={
            paths[0]: FakeMaterial(content=b"graph", description="График"),
            paths[1]: FakeMaterial(content=b"positive"),
            paths[2]: FakeMaterial(content=b"unavailable"),
            paths[3]: FakeMaterial(content=b"negative"),
        }
    )
    events = FakeRunEvents()
    request = RunRequest(
        uuid4(), [], ToolContext(uuid4(), uuid4(), "ai", None), tools, events, asyncio.Event(), 5000
    )

    def image(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompt = messages[-1].parts[0]
        assert isinstance(prompt, UserPromptPart)
        data = next(item.data for item in prompt.content if isinstance(item, BinaryContent))
        if data == b"unavailable":
            raise ValueError("Нет описания")
        return ModelResponse(parts=[TextPart({b"negative": "−12 В", b"positive": "12 В"}[data])])

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart("list_materials", {})])
        parts = [p for p in messages[-1].parts if isinstance(p, ToolReturnPart)]
        if parts[0].tool_name == "list_materials":
            saved = {item.path: item.description for item in parts[0].content}
            assert saved == {paths[0]: "График", **dict.fromkeys(paths[1:])}
            return ModelResponse(
                parts=[
                    ToolCallPart("get_image", {"path": paths[i]}, tool_call_id=f"call-{i}")
                    for i in (3, 2, 1)
                ]
            )
        replies = {p.tool_call_id: p.content for p in parts}
        assert replies["call-3"] == "−12 В"
        assert replies["call-1"] == "12 В"
        failure = next(e for e in events.events if e.type == "run.tool_result" and not e.data["ok"])
        assert failure.data["call_id"] == "call-2"
        assert replies["call-2"] == failure.data["summary"]
        return ModelResponse(parts=[TextPart("Уточните содержимое c.png")])

    monkeypatch.setattr(vision, "get_model", lambda *_: FunctionModel(image))
    agent = Agent(FunctionModel(model), deps_type=RunRequest)
    register_tools(agent)
    await agent.run("Сверь показания", deps=request)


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
