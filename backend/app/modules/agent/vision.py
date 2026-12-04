"""Описание изображения моделью роли vision по контракту 9.4."""

from decimal import Decimal

from pydantic import SecretStr
from pydantic_ai import Agent, BinaryContent
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.usage import RunUsage

from app.core.config import get_settings
from app.modules.agent.contract import ImageDescription, ModelUsage
from app.modules.agent.models import get_model
from app.modules.agent.prompt_loader import render_vision_instructions


def _vision_usage(usage: RunUsage, messages: list[ModelMessage], model_name: str) -> ModelUsage:
    """Считает тариф vision фактически ответившего провайдера, в том числе резерва."""
    settings = get_settings()
    rates = [
        (str(provider.base_url).rstrip("/"), provider.models["vision"])
        for name in (settings.llm_default_provider, settings.llm_fallback_provider)
        if name is not None
        for provider in (settings.llm_providers[name],)
    ]
    cost = Decimal(0)
    for message in messages:
        if not isinstance(message, ModelResponse):
            continue
        model_name = message.model_name or model_name
        url = (message.provider_url or "").rstrip("/")
        candidates = [price for base_url, price in rates if base_url == url]
        price = next((price for price in candidates if price.name == message.model_name), None)
        if price is None and len(candidates) == 1:
            price = candidates[0]
        if price is not None:
            cost += price.input_price * message.usage.input_tokens
            cost += price.output_price * message.usage.output_tokens
    return ModelUsage(
        model=model_name[:100],
        tokens_in=usage.input_tokens,
        tokens_out=usage.output_tokens,
        cost=cost / 1_000_000,
    )


async def describe_image(
    data: bytes, mime: str, *, user_key: SecretStr | None = None
) -> ImageDescription:
    """Возвращает описание и расход; исключения модели обрабатывает вызывающий бэкенд."""
    model = get_model("vision", user_key)
    async with Agent(model, instructions=render_vision_instructions()) as agent:
        result = await agent.run(
            ["Опиши этот скриншот.", BinaryContent(data=data, media_type=mime)]
        )
    return ImageDescription(
        text=result.output,
        usage=_vision_usage(result.usage, result.all_messages(), model.model_name),
    )
