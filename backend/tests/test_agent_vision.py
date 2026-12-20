import asyncio
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import SecretStr
from pydantic_ai import Agent, BinaryContent, RunContext
from pydantic_ai.exceptions import ModelHTTPError, UsageLimitExceeded
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RequestUsage, RunUsage, UsageLimits

from app.modules.agent import planner, vision
from app.modules.agent.contract import RunRequest
from app.modules.agent.tools import register_tools
from app.modules.materials import tasks
from app.modules.projects.tools import ImageData
from tests.fake_make_plan import plan_request
from tests.fake_project_tools import FakeMaterial, FakeProjectTools
from tests.fake_run_events import FakeRunEvents


@pytest.mark.parametrize("mime", ["image/png", "image/jpeg"])
async def test_vision_model_receives_image_and_user_key(
    monkeypatch: pytest.MonkeyPatch, mime: str
) -> None:
    key = SecretStr("test-key")
    image = b"test-image"

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        assert (
            info.instructions
            and "дословно" in info.instructions
            and "неразборчивые" in info.instructions
        )
        prompts = [p for m in messages if isinstance(m, ModelRequest) for p in m.parts]
        prompt = next(p for p in prompts if isinstance(p, UserPromptPart))
        assert isinstance(prompt.content, list)
        binary = next(p for p in prompt.content if isinstance(p, BinaryContent))
        assert (binary.data, binary.media_type) == (image, mime)
        return ModelResponse(parts=[TextPart("Экран\n$ echo '**42**'\n**42**")])

    def get_model(role: str, user_key: SecretStr | None) -> FunctionModel:
        assert role == "vision" and user_key is key
        return FunctionModel(model)

    monkeypatch.setattr(vision, "get_model", get_model)
    result = await vision.describe_image(image, mime, user_key=key)
    assert result.text == "Экран\n$ echo '**42**'\n**42**"
    assert result.usage.tokens_in > 0 and result.usage.tokens_out > 0


async def test_pydantic_test_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        vision, "get_model", lambda role, key: TestModel(custom_output_text="Текст")
    )
    result = await vision.describe_image(b"image", "image/jpeg")
    assert result.text == "Текст"
    assert result.usage.model == "test"


async def test_model_failure_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise ModelHTTPError(status_code=503, model_name="test")

    monkeypatch.setattr(vision, "get_model", lambda role, key: FunctionModel(fail))
    with pytest.raises(ModelHTTPError):
        await vision.describe_image(b"image", "image/png")


async def test_cancellation_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    entered = asyncio.Event()

    async def wait(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        entered.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    monkeypatch.setattr(vision, "get_model", lambda role, key: FunctionModel(wait))
    task = asyncio.create_task(vision.describe_image(b"image", "image/png"))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_vision_cost_uses_actual_fallback_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    price = SimpleNamespace(
        name="vision-backup", input_price=Decimal("2"), output_price=Decimal("4")
    )
    provider = SimpleNamespace(base_url="https://backup.test/", models={"vision": price})
    settings = SimpleNamespace(
        llm_default_provider=None,
        llm_fallback_provider="backup",
        llm_providers={"backup": provider},
    )
    monkeypatch.setattr(vision, "get_settings", lambda: settings)
    response = ModelResponse(
        parts=[TextPart("ok")],
        model_name="vision-backup",
        provider_url="https://backup.test",
        usage=RequestUsage(input_tokens=100, output_tokens=50),
    )
    result = vision._vision_usage(
        RunUsage(input_tokens=100, output_tokens=50), [response], "fallback"
    )
    assert result.model == "vision-backup"
    assert result.cost == Decimal("0.0004")


def test_materials_uses_vision_only_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        tasks, "get_settings", lambda: SimpleNamespace(material_describe_images=True)
    )
    assert tasks.describer() is vision.describe_image
    monkeypatch.setattr(
        tasks, "get_settings", lambda: SimpleNamespace(material_describe_images=False)
    )
    assert tasks.describer() is None


@pytest.mark.parametrize("route", ["chat", "plan"])
@pytest.mark.parametrize(("limit", "token_limit"), [(1, 1000), (2, 1000), (3, 1000), (3, 100)])
async def test_image_tool_shares_budget_and_returns_only_text(
    monkeypatch: pytest.MonkeyPatch, route: str, limit: int, token_limit: int
) -> None:
    path = "materials/test-result.png"
    data = await asyncio.to_thread(
        (Path(__file__).parents[2] / "templates/_examples/lab-logic" / path).read_bytes
    )
    tools = FakeProjectTools(materials={path: FakeMaterial(content=data)})
    request = await plan_request(tools, max_tokens=token_limit)
    expected_calls = min(limit, 2) if token_limit == 100 else limit
    calls = []

    def main(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        calls.append("main")
        if len(calls) == 1:
            parts = [ToolCallPart("get_image", {"path": path})]
        else:
            assert len(messages[-1].parts) == 1
            reply = messages[-1].parts[0]
            assert isinstance(reply, ToolReturnPart) and reply.content == "Описание"
            parts = (
                [TextPart("Готово")]
                if route == "chat"
                else [ToolCallPart(info.output_tools[0].name, {"sections": []})]
            )
        return ModelResponse(parts=parts, usage=RequestUsage(input_tokens=10, output_tokens=4))

    def image(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        calls.append("vision")
        prompt = messages[-1].parts[0]
        assert isinstance(prompt, UserPromptPart)
        assert any(isinstance(p, BinaryContent) and p.data == data for p in prompt.content)
        return ModelResponse(
            parts=[TextPart("Описание")],
            provider_url="https://vision.test",
            usage=RequestUsage(input_tokens=100, output_tokens=50),
        )

    rates = SimpleNamespace(name="image", input_price=Decimal(2), output_price=Decimal(4))
    provider = SimpleNamespace(base_url="https://vision.test", models={"vision": rates})
    settings = SimpleNamespace(
        llm_default_provider="local",
        llm_fallback_provider=None,
        llm_providers={"local": provider},
        agent_run_max_requests=limit,
    )
    monkeypatch.setattr(vision, "get_settings", lambda: settings)
    monkeypatch.setattr(vision, "get_model", lambda role, key: FunctionModel(image))
    if route == "plan":
        monkeypatch.setattr(planner, "get_settings", lambda: settings)
        monkeypatch.setattr(planner, "get_model", lambda role, key: FunctionModel(main))
        result = await planner.make_plan(request)
        assert result.status == ("done" if expected_calls == 3 else "failed")
        tokens, cost = result.usage.tokens_in, result.usage.cost
    else:
        agent = Agent(FunctionModel(main), deps_type=RunRequest)
        costs = register_tools(agent)
        deps = RunRequest(
            request.run_id,
            request.history,
            request.context,
            tools,
            FakeRunEvents(),
            request.cancel,
            request.max_tokens,
        )
        usage = RunUsage()
        operation = agent.run(
            "Посмотри изображение",
            deps=deps,
            usage=usage,
            usage_limits=UsageLimits(request_limit=limit, total_tokens_limit=token_limit),
        )
        if expected_calls < 3:
            with pytest.raises(UsageLimitExceeded):
                await operation
        else:
            assert (await operation).output == "Готово"
        tokens, cost = usage.input_tokens, costs.total
    assert calls == ["main", "vision", "main"][:expected_calls]
    assert tokens == [10, 110, 120][expected_calls - 1]
    output_tokens = result.usage.tokens_out if route == "plan" else usage.output_tokens
    assert output_tokens == [4, 54, 58][expected_calls - 1]
    assert cost == (Decimal("0.0004") if limit >= 2 else Decimal(0))


async def test_image_description_reused_only_for_same_data_in_one_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = b"first"

    class Images(FakeProjectTools):
        async def get_image(self, path: str) -> ImageData:
            return ImageData(data=data, mime="image/png")

    calls = 0

    def image(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal calls
        calls += 1
        return ModelResponse(parts=[TextPart(str(calls))])

    model = FunctionModel(image)
    monkeypatch.setattr(vision, "get_model", lambda role, key: model)
    ctx = RunContext(deps=await plan_request(Images()), model=model, usage=RunUsage())
    costs = vision.VisionCosts()
    assert await costs.read(ctx, "a.png") == "1"
    assert await costs.read(ctx, "a.png") == "1"
    data = b"changed"
    assert await costs.read(ctx, "a.png") == "2"
    assert await vision.VisionCosts().read(ctx, "a.png") == "3"
