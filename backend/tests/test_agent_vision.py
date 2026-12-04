import asyncio
from decimal import Decimal
from types import SimpleNamespace

import pytest
from pydantic import SecretStr
from pydantic_ai import BinaryContent
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RequestUsage, RunUsage

from app.modules.agent import vision
from app.modules.materials import tasks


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
