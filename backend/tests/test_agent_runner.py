import asyncio
import json
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
import structlog
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel

from app.modules.agent import runner
from app.modules.agent.contract import HistoryMessage, RunRequest
from app.modules.agent.request_history import compact_file_history
from app.modules.projects.tools import FileText, MaterialText, ToolContext
from tests.fake_project_tools import DEFAULT_GUIDE, FakeMaterial, FakeProjectTools, build_ok
from tests.fake_run_events import FakeRunEvents


@pytest.mark.parametrize(
    "cancel_after,max_tokens,status",
    [
        (None, 5000, "done"),
        (5, 5000, "cancelled"),
        (None, 1, "failed"),
    ],
)
async def test_streamed_run(
    monkeypatch: pytest.MonkeyPatch, cancel_after: int | None, max_tokens: int, status: str
) -> None:
    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | DeltaToolCalls]:
        assert info.function_tools
        assert info.instructions and "`sections/goal.tex`" in info.instructions
        assert isinstance(messages[1], ModelResponse)
        assert messages[1].parts == [TextPart("Уточните задачу.")]
        if len(messages) == 3:
            yield {
                0: DeltaToolCall(
                    "edit_file", '{"path":"main.tex","old":"old","new":"new"}', tool_call_id="edit"
                ),
                1: DeltaToolCall("compile", "{}", tool_call_id="build"),
            }
        else:
            yield "Отчёт "
            yield "собран."

    tools = FakeProjectTools({"main.tex": "old"}, builds=[build_ok()])
    cancel = asyncio.Event()
    events = FakeRunEvents(cancel, cancel_after=cancel_after)
    history = [
        HistoryMessage(role="user", text="Здравствуйте"),
        HistoryMessage(role="assistant", text="Уточните задачу."),
        HistoryMessage(role="user", text="Соберите отчёт"),
    ]
    request = RunRequest(
        uuid4(),
        history,
        ToolContext(uuid4(), uuid4(), "ai", None),
        tools,
        events,
        cancel,
        max_tokens,
    )
    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=stream)
    )

    result = await runner.run_agent(request)

    assert result.status == status
    assert result.usage.tokens_in > 0
    assert result.text == events.text
    if status == "failed":
        assert result.error == runner.LIMIT_ERROR + runner.LIMIT_CONTINUATION
        assert "Правки сохранены" not in result.error
        assert (await tools.read_file("main.tex")).text == "1\told"
        assert events.types == []
    else:
        assert result.usage.tokens_out > 0
        assert (await tools.read_file("main.tex")).text == "1\tnew"
        assert events.types[:4] == ["run.tool_call", "run.tool_result"] * 2
        assert result.text == ("Отчёт " if cancel_after else "Отчёт собран.")


async def test_cancel_interrupts_model_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    cancel = asyncio.Event()
    entered = asyncio.Event()

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        entered.set()
        await asyncio.Event().wait()
        yield "Опоздавший ответ"

    request = RunRequest(
        uuid4(),
        [HistoryMessage(role="user", text="Соберите отчёт")],
        ToolContext(uuid4(), uuid4(), "ai", None),
        FakeProjectTools(),
        FakeRunEvents(),
        cancel,
        5000,
    )
    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=stream)
    )
    async with asyncio.timeout(2):
        task = asyncio.create_task(runner.run_agent(request))
        await entered.wait()
        cancel.set()
        assert (await task).status == "cancelled"


async def test_run_survives_sloppy_tool_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    # Так вела себя живая модель на B2.9: list_files с {"path": "."}, потом мусорные
    # аргументы. С одним повтором PydanticAI весь прогон падал с MODEL_ERROR.
    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | DeltaToolCalls]:
        step = sum(isinstance(message, ModelResponse) for message in messages)
        if step == 0:
            yield {0: DeltaToolCall("list_files", '{"path":"."}', tool_call_id="list")}
        elif step in (1, 2):
            yield {0: DeltaToolCall("read_file", '{"file":"main.tex"}', tool_call_id=f"bad{step}")}
        elif step == 3:
            yield {0: DeltaToolCall("read_file", '{"path":"main.tex"}', tool_call_id="read")}
        else:
            yield "Готово."

    events = FakeRunEvents()
    request = RunRequest(
        uuid4(),
        [HistoryMessage(role="user", text="Соберите отчёт")],
        ToolContext(uuid4(), uuid4(), "ai", None),
        FakeProjectTools({"main.tex": "текст"}),
        events,
        asyncio.Event(),
        50_000,
    )
    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=stream)
    )

    result = await runner.run_agent(request)

    assert (result.status, result.text, result.error) == ("done", "Готово.", None)
    tool_events = [event for event in events.events if event.type.startswith("run.tool_")]
    assert [event.data["call_id"] for event in tool_events] == ["list", "list", "read", "read"]
    assert all(event.data["ok"] for event in tool_events[1::2])


async def test_model_failure_returns_safe_error(monkeypatch: pytest.MonkeyPatch) -> None:
    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        yield "Начало "
        raise ModelHTTPError(500, "test", body={"error": "чувствительные данные"})

    run_id, project_id = uuid4(), uuid4()
    request = RunRequest(
        run_id,
        [HistoryMessage(role="user", text="Соберите отчёт")],
        ToolContext(project_id, uuid4(), "ai", None),
        FakeProjectTools(),
        FakeRunEvents(),
        asyncio.Event(),
        5000,
    )
    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=stream)
    )
    with structlog.testing.capture_logs() as logs:
        result = await runner.run_agent(request)
    assert (result.status, result.text, result.error) == ("failed", "Начало ", runner.MODEL_ERROR)
    # Причина — в логе воркера, тело ответа провайдера — нет.
    failed = [log for log in logs if log["event"] == "agent_model_failed"]
    assert [log["errors"] for log in failed] == [["ModelHTTPError 500 test"]]
    # По run_id сбой находится в логе: только id, без текста студента.
    assert [(log["run_id"], log["project_id"]) for log in failed] == [
        (str(run_id), str(project_id))
    ]
    assert "Соберите отчёт" not in repr(logs)
    assert "чувствительные данные" not in repr(logs)


def test_usage_prices_each_response_at_its_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    from decimal import Decimal

    from pydantic_ai.usage import RequestUsage, RunUsage

    from app.core.config import LLMModelSettings, LLMProviderSettings, Settings

    providers = {
        name: LLMProviderSettings(
            base_url=f"https://{name}.example.invalid/v1",
            models={
                role: LLMModelSettings(name="same-model", input_price=price, output_price=price)
                for role in ("main", "fast", "vision")
            },
        )
        for name, price in (("primary", 1), ("backup", 5))
    }
    settings = Settings(
        _env_file=None,
        llm_providers=providers,
        llm_default_provider="primary",
        llm_fallback_provider="backup",
    )
    monkeypatch.setattr(runner, "get_settings", lambda: settings)
    messages = [
        ModelResponse(
            parts=[TextPart("Ответ")],
            model_name="same-model",
            provider_url=f"https://{name}.example.invalid/v1/",
            usage=RequestUsage(input_tokens=100, output_tokens=10),
        )
        for name in providers
    ]

    usage = runner._usage(RunUsage(input_tokens=200, output_tokens=20), messages, "default")

    assert (usage.model, usage.tokens_in, usage.tokens_out, usage.cost) == (
        "same-model",
        200,
        20,
        Decimal("0.00066"),
    )


async def test_request_limit_has_own_message(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import Settings

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | DeltaToolCalls]:
        yield {0: DeltaToolCall("list_files", "{}", tool_call_id="list")}

    request = RunRequest(
        uuid4(),
        [HistoryMessage(role="user", text="Покажи файлы")],
        ToolContext(uuid4(), uuid4(), "ai", None),
        FakeProjectTools(),
        FakeRunEvents(),
        asyncio.Event(),
        200_000,
    )
    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=stream)
    )
    monkeypatch.setattr(
        runner, "get_settings", lambda: Settings(_env_file=None, agent_run_max_requests=1)
    )
    result = await runner.run_agent(request)
    assert result.status == "failed"
    assert result.error == runner.REQUEST_LIMIT_ERROR + runner.LIMIT_CONTINUATION
    assert "Правки сохранены" not in result.error
    assert "следующим сообщением" in result.error


@pytest.mark.parametrize("deleted", [False, True])
async def test_request_limit_after_saved_edit(
    monkeypatch: pytest.MonkeyPatch, deleted: bool
) -> None:
    from app.core.config import Settings

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | DeltaToolCalls]:
        calls = {
            0: DeltaToolCall(
                "edit_file", '{"path":"main.tex","old":"old","new":"new"}', tool_call_id="edit"
            )
        }

        if deleted:
            calls[1] = DeltaToolCall("delete_file", '{"path":"main.tex"}', tool_call_id="delete")
        yield calls

    tools = FakeProjectTools({"main.tex": "old"})
    request = RunRequest(
        uuid4(),
        [HistoryMessage(role="user", text="Исправь")],
        ToolContext(uuid4(), uuid4(), "ai", None),
        tools,
        FakeRunEvents(),
        asyncio.Event(),
        200_000,
    )
    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=stream)
    )
    monkeypatch.setattr(
        runner, "get_settings", lambda: Settings(_env_file=None, agent_run_max_requests=1)
    )
    result = await runner.run_agent(request)
    assert result.status == "failed"
    assert (
        result.error
        == runner.REQUEST_LIMIT_ERROR
        + (" Удалены main.tex." if deleted else " Правки сохранены в файлах main.tex.")
        + runner.LIMIT_CONTINUATION
    )
    if not deleted:
        assert (await tools.read_file("main.tex")).text == "1\tnew"


async def test_unexpected_model_output_is_not_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    from pydantic_ai.exceptions import UnexpectedModelBehavior

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        raise UnexpectedModelBehavior("личный текст модели")
        yield ""

    request = RunRequest(
        uuid4(),
        [HistoryMessage(role="user", text="Запрос")],
        ToolContext(uuid4(), uuid4(), "ai", None),
        FakeProjectTools(),
        FakeRunEvents(),
        asyncio.Event(),
        5000,
    )
    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=stream)
    )
    with structlog.testing.capture_logs() as logs:
        result = await runner.run_agent(request)
    assert result.error == runner.MODEL_ERROR
    assert "личный текст модели" not in repr(logs)
    assert any(log.get("errors") == ["UnexpectedModelBehavior"] for log in logs)


async def test_token_limit_counts_all_model_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | DeltaToolCalls]:
        step = sum(isinstance(message, ModelResponse) for message in messages)
        if step < 2:
            yield {0: DeltaToolCall("list_files", "{}", tool_call_id=f"list{step}")}
        else:
            yield "Готово"

    def make_request(limit: int) -> RunRequest:
        return RunRequest(
            uuid4(),
            [HistoryMessage(role="user", text="Покажи файлы")],
            ToolContext(uuid4(), uuid4(), "ai", None),
            FakeProjectTools(),
            FakeRunEvents(),
            asyncio.Event(),
            limit,
        )

    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=stream)
    )
    baseline = await runner.run_agent(make_request(200_000))
    assert baseline.status == "done"
    assert baseline.usage.tokens_in + baseline.usage.tokens_out > 10
    limited = await runner.run_agent(
        make_request(baseline.usage.tokens_in + baseline.usage.tokens_out - 1)
    )
    assert limited.status == "failed"
    assert limited.error == runner.LIMIT_ERROR + runner.LIMIT_CONTINUATION
    assert limited.usage.tokens_in + limited.usage.tokens_out >= (
        baseline.usage.tokens_in + baseline.usage.tokens_out
    )


async def test_guide_tool_only_sends_details_missing_from_instructions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools = FakeProjectTools()
    guide = await tools.get_template_guide()
    tools.calls.clear()

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | DeltaToolCalls]:
        assert info.instructions and guide.macros[0].usage in info.instructions
        if not any(isinstance(m, ModelResponse) for m in messages):
            yield {0: DeltaToolCall("get_template_guide", "{}", tool_call_id="guide")}
        else:
            metadata = next(p.content for p in messages[-1].parts if isinstance(p, ToolReturnPart))
            assert metadata == {
                "slug": guide.slug,
                "sections": [{"id": s.id, "file": s.file} for s in guide.sections],
                "fields": [
                    {"key": f.key, "macro": f.macro, "value": f.value} for f in guide.fields
                ],
            }
            yield "Готово."

    request = RunRequest(
        uuid4(),
        [HistoryMessage(role="user", text="Уточни данные шаблона")],
        ToolContext(uuid4(), uuid4(), "ai", None),
        tools,
        FakeRunEvents(),
        asyncio.Event(),
        10_000,
    )
    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=stream)
    )
    result = await runner.run_agent(request)
    assert result.status == "done"
    assert tools.calls.count("get_template_guide") == 1


async def test_old_file_payloads_are_compacted_only_in_provider_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.modules.agent.request_history import SAVED_PAYLOAD

    material = "Входные данные, включающие контрольный факт. " * 120
    draft = "Сохранённый текст отчёта. " * 120
    calls = [
        ("read_material", {"path": "materials/source.txt"}, "material"),
        ("write_file", {"path": "main.tex", "content": draft}, "write"),
        ("read_file", {"path": "main.tex"}, "read"),
        ("list_files", {}, "files"),
    ]
    step = 0

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | DeltaToolCalls]:
        nonlocal step
        returns = {
            part.tool_call_id: part.content
            for message in messages
            for part in message.parts
            if isinstance(part, ToolReturnPart)
        }
        requests = {
            part.tool_call_id: part
            for message in messages
            for part in message.parts
            if isinstance(part, ToolCallPart)
        }
        if 1 <= step < 3:
            assert isinstance(returns["material"], MaterialText)
            assert returns["material"].text == material
        if 2 <= step < 4:
            assert requests["write"].args_as_dict()["content"] == draft
        if step == 4:
            assert isinstance(returns["material"], MaterialText)
            assert returns["material"].text == material
            assert requests["material"].args_as_dict()["path"] == "materials/source.txt"
            assert requests["write"].args_as_dict() == {
                "path": "main.tex",
                "content": SAVED_PAYLOAD,
            }
            assert isinstance(returns["read"], FileText)
            assert draft.strip() in returns["read"].text
            yield "Готово."
            return
        name, args, call_id = calls[step]
        step += 1
        yield {0: DeltaToolCall(name, json.dumps(args), tool_call_id=call_id)}

    tools = FakeProjectTools(
        {"main.tex": "old"},
        materials={"materials/source.txt": FakeMaterial(content=material, text=material)},
    )
    request = RunRequest(
        uuid4(),
        [HistoryMessage(role="user", text="Сделай отчёт")],
        ToolContext(uuid4(), uuid4(), "ai", None),
        tools,
        FakeRunEvents(),
        asyncio.Event(),
        100_000,
    )
    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=stream)
    )
    result = await runner.run_agent(request)
    assert result.status == "done"
    assert result.usage.tokens_in > 0
    assert tools.content("main.tex") == draft


async def test_agent_honors_requested_source_ranges(monkeypatch: pytest.MonkeyPatch) -> None:
    material = "А" * 20_000 + "Контрольное значение"
    file = "\n".join(f"Строка {i}" for i in range(1, 514))

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | DeltaToolCalls]:
        latest = {
            part.tool_name: part.content
            for part in messages[-1].parts
            if isinstance(part, ToolReturnPart)
        }
        if not latest:
            yield {
                0: DeltaToolCall(
                    "read_file", '{"path":"main.tex","end_line":513}', tool_call_id="file"
                ),
                1: DeltaToolCall(
                    "read_material",
                    '{"path":"materials/source.txt","limit":30000}',
                    tool_call_id="material",
                ),
            }
            return
        assert latest["read_file"].end_line == 513
        assert latest["read_material"].text == material
        yield "Готово."

    tools = FakeProjectTools(
        {"main.tex": file},
        materials={"materials/source.txt": FakeMaterial(content=material, text=material)},
    )
    request = RunRequest(
        uuid4(),
        [HistoryMessage(role="user", text="Посмотри конец материалов")],
        ToolContext(uuid4(), uuid4(), "ai", None),
        tools,
        FakeRunEvents(),
        asyncio.Event(),
        100_000,
    )
    monkeypatch.setattr(
        runner, "get_model", lambda role, key: FunctionModel(stream_function=stream)
    )
    assert (await runner.run_agent(request)).status == "done"


def test_distinct_material_pages_remain_after_a_section_is_written() -> None:
    pages = [
        MaterialText(text=character * 400, offset=index * 400, total=1200)
        for index, character in enumerate("абв")
    ]
    messages: list[ModelMessage] = []
    for index, page in enumerate([*pages, pages[0]]):
        call_id = f"page-{index}"
        messages.extend(
            [
                ModelResponse(
                    parts=[
                        ToolCallPart(
                            "read_material",
                            {"path": "materials/source.txt", "offset": page.offset},
                            call_id,
                        )
                    ]
                ),
                ModelRequest(parts=[ToolReturnPart("read_material", page, call_id)]),
            ]
        )

    messages.extend(
        [
            ModelResponse(
                parts=[
                    ToolCallPart("write_file", {"path": "main.tex", "content": "черновик"}, "draft")
                ]
            ),
            ModelRequest(parts=[ToolReturnPart("write_file", {"path": "main.tex"}, "draft")]),
            ModelResponse(parts=[ToolCallPart("list_files", {}, "files")]),
            ModelRequest(parts=[ToolReturnPart("list_files", [], "files")]),
        ]
    )
    compacted = compact_file_history(messages)
    content = {
        part.tool_call_id: part.content
        for message in compacted
        if isinstance(message, ModelRequest)
        for part in message.parts
        if isinstance(part, ToolReturnPart)
    }
    assert set(content["page-0"]) == {"offset", "total", "note"}
    assert [content[f"page-{i}"] for i in (3, 1, 2)] == pages
    assert messages[1].parts[0].content == pages[0]


def test_larger_read_covers_only_unchanged_prefix() -> None:
    first = MaterialText(text="а" * 1200, offset=0, total=3000)
    larger = MaterialText(text=first.text + "б" * 1000, offset=0, total=3000)
    changed = larger.model_copy(update={"text": "в" * 2200})
    messages: list[ModelMessage] = []
    for index, value in enumerate([first, larger, changed]):
        call_id = str(index)
        messages.extend(
            [
                ModelResponse(
                    parts=[ToolCallPart("read_material", {"path": "materials/a.txt"}, call_id)]
                ),
                ModelRequest(parts=[ToolReturnPart("read_material", value, call_id)]),
            ]
        )
    compact = compact_file_history(messages)
    assert set(compact[1].parts[0].content) == {"offset", "total", "note"}
    assert compact[3].parts[0].content == larger
    assert compact[5].parts[0].content == changed
    assert messages[1].parts[0].content == first


def test_only_identical_guides_and_same_file_versions_are_compacted() -> None:
    file = FileText(
        path="main.tex", version=1, text="1\t" + "a" * 1000, start_line=1, end_line=1, total_lines=1
    )
    messages: list[ModelMessage] = [
        ModelRequest(
            parts=[
                ToolReturnPart("get_template_guide", DEFAULT_GUIDE, "g1"),
                ToolReturnPart("get_template_guide", DEFAULT_GUIDE, "g2"),
            ]
        )
    ]
    for i, version in enumerate((1, 2, 2)):
        call_id = str(i)
        messages.extend(
            [
                ModelResponse(parts=[ToolCallPart("read_file", {"path": file.path}, call_id)]),
                ModelRequest(
                    parts=[
                        ToolReturnPart(
                            "read_file", file.model_copy(update={"version": version}), call_id
                        )
                    ]
                ),
            ]
        )
    compact = compact_file_history(messages)
    assert isinstance(compact[0].parts[0].content, str)
    assert compact[0].parts[1].content == DEFAULT_GUIDE
    assert compact[2].parts[0].content == file
    assert "text" not in compact[4].parts[0].content
    assert compact[4].parts[0].content["version"] == 2
    assert compact[6].parts[0].content.text == file.text


def test_reused_call_id_does_not_cross_rounds() -> None:
    text = "a" * 1200
    page = MaterialText(text=text, offset=0, total=len(text))
    messages: list[ModelMessage] = []
    for name, path, content in [
        ("write_file", "a.tex", "Ошибка записи"),
        ("write_file", "b.tex", {"path": "b.tex"}),
        ("read_material", "materials/a", page),
        ("read_material", "materials/b", page),
    ]:
        args = {"path": path}
        if name == "write_file":
            args["content"] = text
        messages.extend(
            [
                ModelResponse(parts=[ToolCallPart(name, args, "same")]),
                ModelRequest(parts=[ToolReturnPart(name, content, "same")]),
            ]
        )
    compact = compact_file_history(messages)
    assert compact[0].parts[0].args_as_dict()["content"] == text
    assert compact[2].parts[0].args_as_dict()["content"] != text
    assert compact[5].parts[0].content == compact[7].parts[0].content == page


def test_recreated_file_is_not_reported_as_deleted() -> None:
    state = runner.RunState()
    state.record_mutation("sections/a.tex", False)
    state.record_mutation("sections", True)
    assert not state.changed_paths
    state.record_mutation("sections/a.tex", False)
    assert state.changed_paths == {"sections/a.tex"}
    assert not state.deleted_paths


def test_mutations_track_equivalent_unicode_paths() -> None:
    state = runner.RunState()
    state.record_mutation("файл/main.tex", False)
    state.record_mutation("фаи\u0306л", True)
    assert not state.changed_paths and state.deleted_paths == {"файл"}
    state.record_mutation("фаи\u0306л/main.tex", False)
    assert not state.deleted_paths and state.changed_paths == {"файл/main.tex"}


def test_only_instruction_guide_is_reduced_without_mutating_the_tool_result() -> None:
    other = DEFAULT_GUIDE.model_copy(update={"ai_rules": "Другие правила"})
    messages = [
        ModelRequest(parts=[ToolReturnPart("get_template_guide", guide, str(i))])
        for i, guide in enumerate([DEFAULT_GUIDE, DEFAULT_GUIDE, other])
    ]
    compact = compact_file_history(messages, guide=DEFAULT_GUIDE)
    assert isinstance(compact[0].parts[0].content, str)
    assert compact[1].parts[0].content["slug"] == DEFAULT_GUIDE.slug
    assert compact[2].parts[0].content == other
    assert messages[1].parts[0].content == DEFAULT_GUIDE
