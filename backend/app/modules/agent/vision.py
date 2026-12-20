"""Описание изображения моделью роли vision по контракту 9.4."""

import asyncio
import hashlib
from dataclasses import dataclass, field
from decimal import Decimal

from pydantic import SecretStr
from pydantic_ai import Agent, BinaryContent, RunContext
from pydantic_ai.exceptions import FallbackExceptionGroup, ModelAPIError, UnexpectedModelBehavior
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.usage import RunUsage, UsageLimits

from app.core.config import get_settings
from app.modules.agent.contract import ImageDescription, ModelUsage, PlanRequest, RunRequest
from app.modules.agent.models import get_model
from app.modules.agent.prompt_loader import render_vision_instructions
from app.modules.projects.tools import ToolError, ToolErrorCode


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
    return await _describe(data, mime, user_key, RunUsage(), None, VisionCosts())


@dataclass
class VisionCosts:
    """Стоимость вложенных ответов, которых нет в истории основной модели."""

    total: Decimal = Decimal(0)

    _descriptions: dict[tuple[str, bytes], str] = field(default_factory=dict, repr=False)

    async def read(self, ctx: RunContext[RunRequest] | RunContext[PlanRequest], path: str) -> str:
        # Доступ и содержимое проверяем заново. Кеш живёт только в этом прогоне.
        image = await ctx.deps.tools.get_image(path)
        key = (image.mime, (await asyncio.to_thread(hashlib.sha256, image.data)).digest())
        if key in self._descriptions:
            return self._descriptions[key]
        try:
            result = await _describe(
                image.data, image.mime, ctx.deps.user_key, ctx.usage, ctx.usage_limits, self
            )
        except (ValueError, ModelAPIError, FallbackExceptionGroup, UnexpectedModelBehavior) as exc:
            raise ToolError(ToolErrorCode.INTERNAL, "Не удалось описать изображение.") from exc
        self._descriptions[key] = result.text
        return result.text


async def _describe(
    data: bytes,
    mime: str,
    user_key: SecretStr | None,
    usage: RunUsage,
    limits: UsageLimits | None,
    costs: VisionCosts,
) -> ImageDescription:
    model = get_model("vision", user_key)
    async with (
        Agent(model, instructions=render_vision_instructions()) as agent,
        agent.iter(
            ["Опиши этот скриншот.", BinaryContent(data=data, media_type=mime)],
            usage=usage,
            usage_limits=limits,
        ) as run,
    ):
        try:
            async for _ in run:
                pass
        finally:
            measured = _vision_usage(usage, run.new_messages(), model.model_name)
            costs.total += measured.cost
        if run.result is None:
            raise RuntimeError("Модель завершилась без описания")
        return ImageDescription(text=run.result.output, usage=measured)
