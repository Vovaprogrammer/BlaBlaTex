"""Потоковый прогон агента по контракту 9.4."""

import asyncio
from contextlib import suppress
from dataclasses import dataclass, field
from decimal import Decimal

import structlog
from pydantic_ai import Agent
from pydantic_ai.exceptions import (
    FallbackExceptionGroup,
    ModelAPIError,
    ModelHTTPError,
    RunCancelled,
    UnexpectedModelBehavior,
    UsageLimitExceeded,
)
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
    UserPromptPart,
)
from pydantic_ai.usage import RunUsage, UsageLimits

from app.core.config import get_settings
from app.modules.agent.contract import ModelUsage, RunRequest, RunResult, RunStatus
from app.modules.agent.fix_loop import FixLoop, FixLoopStopped
from app.modules.agent.models import get_model
from app.modules.agent.prompt_loader import render_instructions
from app.modules.agent.request_history import CompactFileHistory
from app.modules.agent.tools import register_tools
from app.modules.agent.vision import VisionCosts
from app.modules.projects.paths import validate_path
from app.modules.projects.tools import BuildResult, ToolError, ToolErrorCode
from app.modules.vkr_proposals.tools import ProposalTools

LIMIT_ERROR = "Превышен лимит токенов прогона."
REQUEST_LIMIT_ERROR = "Превышен лимит запросов модели за прогон."
LIMIT_CONTINUATION = " Работу можно продолжить следующим сообщением."
PLAN_CONTINUATION = " В следующем сообщении укажите, какие разделы дописать и по каким материалам."
MODEL_ERROR = "Модель сейчас недоступна. Попробуйте ещё раз."
CONFIG_ERROR = "Модель для чата не настроена."
# Сколько раз модель может исправить вызов инструмента с неверными аргументами. По умолчанию
# в PydanticAI один повтор: слабой модели его не хватает, и прогон падает с ошибкой модели.
TOOL_RETRIES = 3

logger = structlog.get_logger(__name__)


@dataclass
class RunState:
    """Общие лимиты, история расходов и политика сборки одного прогона."""

    usage: RunUsage = field(default_factory=RunUsage)
    messages: list[ModelMessage] = field(default_factory=list)
    fix_loop: FixLoop = field(default_factory=FixLoop)
    vision: VisionCosts = field(default_factory=VisionCosts)
    model: str = ""
    pending_build: BuildResult | None = None
    changed_paths: set[str] = field(default_factory=set)
    deleted_paths: set[str] = field(default_factory=set)
    planned_report: bool = False

    def measured_usage(self) -> ModelUsage:
        """Суммирует расходы основной модели и всех описаний изображений прогона."""
        return _usage(self.usage, self.messages, self.model, self.vision.total)

    def record_compile(self, result: BuildResult) -> None:
        """Запоминает ошибку последней сборки модели до обработки оркестратором."""
        self.pending_build = result if result.status != "ok" else None

    def record_mutation(self, path: str, deleted: bool) -> None:
        """Запоминает успешно изменённый путь и сбрасывает прежнюю диагностику."""
        path = validate_path(path)
        if deleted:
            self.changed_paths = {
                p for p in self.changed_paths if p != path and not p.startswith(path + "/")
            }
            self.deleted_paths.add(path)
        else:
            self.deleted_paths = {
                p for p in self.deleted_paths if p != path and not path.startswith(p + "/")
            }
            self.changed_paths.add(path)
        self.pending_build = None


async def run_agent(request: RunRequest) -> RunResult:
    """Запускает агента с инструментами проекта и публикует текст по мере получения."""
    state = RunState(planned_report=request.plan is not None)
    if request.plan is not None:
        from app.modules.agent.section_generation import run_sections

        return await run_sections(request, state)
    return await _run_single(request, state)


async def _run_single(request: RunRequest, state: RunState) -> RunResult:
    """Одна модельная сессия с общим учётом всего прогона."""
    usage = state.usage
    messages = state.messages
    initial_requests = usage.requests
    chunks: list[str] = []
    status: RunStatus = "done"
    error: str | None = None
    if request.cancel.is_set():
        return RunResult(status="cancelled", text="", usage=state.measured_usage())
    try:
        guide = await request.tools.get_template_guide()
    except ToolError as exc:
        if exc.code != ToolErrorCode.NOT_FOUND:
            raise
        # Старый проект может ссылаться на шаблон, удалённый из реестра.
        guide = None
    instructions = render_instructions(guide)
    try:
        model = get_model("main", request.user_key)
    except ValueError:
        return RunResult(status="failed", text="", error=CONFIG_ERROR, usage=state.measured_usage())

    agent = Agent(
        model,
        deps_type=RunRequest,
        instructions=instructions,
        retries={"tools": TOOL_RETRIES},
        capabilities=[CompactFileHistory(guide=guide)],
    )
    register_tools(
        agent,
        vision_costs=state.vision,
        guide=guide,
        fix_loop=state.fix_loop,
        on_compile=state.record_compile,
        on_mutation=state.record_mutation,
    )
    history = [
        ModelRequest(parts=[UserPromptPart(message.text)])
        if message.role == "user"
        else ModelResponse(parts=[TextPart(message.text)])
        for message in request.history[:-1]
    ]
    async with (
        agent,
        agent.run_stream_events(
            request.history[-1].text,
            message_history=history,
            deps=request,
            usage=usage,
            usage_limits=UsageLimits(
                request_limit=get_settings().agent_run_max_requests,
                total_tokens_limit=request.max_tokens,
            ),
        ) as stream,
    ):

        async def cancel_on_request() -> None:
            await request.cancel.wait()
            stream.cancel()

        watcher = asyncio.create_task(cancel_on_request())
        try:
            async for event in stream:
                if request.cancel.is_set():
                    stream.cancel()
                    break
                if isinstance(event, PartStartEvent) and isinstance(event.part, TextPart):
                    delta = event.part.content
                elif isinstance(event, PartDeltaEvent) and isinstance(event.delta, TextPartDelta):
                    delta = event.delta.content_delta
                else:
                    continue
                if delta:
                    chunks.append(delta)
                    await request.events.delta(delta)
        except FixLoopStopped as exc:
            status, error = "failed", str(exc)
        except RunCancelled:
            status = "cancelled"
        except UsageLimitExceeded as exc:
            status = "failed"
            error = REQUEST_LIMIT_ERROR if "request_limit" in exc.message else LIMIT_ERROR
            if isinstance(request.tools, ProposalTools):
                error += " Предложение не создано. Файлы проекта не изменены."
            else:
                for paths, label in (
                    (state.changed_paths, "Правки сохранены в файлах"),
                    (state.deleted_paths, "Удалены"),
                ):
                    if paths:
                        files = ", ".join(sorted(paths)[:5])
                        remaining = len(paths) - 5
                        extra = f" и ещё {remaining}" if remaining > 0 else ""
                        error += f" {label} {files}{extra}."
                error += PLAN_CONTINUATION if state.planned_report else LIMIT_CONTINUATION
            _log_failure(request, exc)
        except (ModelAPIError, FallbackExceptionGroup, UnexpectedModelBehavior) as exc:
            status, error = "failed", MODEL_ERROR
            _log_failure(request, exc)
        finally:
            watcher.cancel()
            with suppress(asyncio.CancelledError):
                await watcher
        # При ранней отмене граф мог ещё не начать выполнение.
        if usage.requests > initial_requests:
            messages.extend(stream.new_messages())
    state.model = model.model_name
    if request.cancel.is_set():
        status, error = "cancelled", None
    return RunResult(
        status=status,
        text="".join(chunks),
        error=error,
        usage=state.measured_usage(),
    )


def _log_failure(request: RunRequest, exc: Exception) -> None:
    """Почему прогон не удался — в лог воркера: студент видит только общее сообщение.

    Без тела ответа провайдера и текста модели: только тип ошибки и HTTP-статус.
    """
    errors = list(exc.exceptions) if isinstance(exc, FallbackExceptionGroup) else [exc]
    logger.warning(
        "agent_model_failed",
        run_id=str(request.run_id),
        project_id=str(request.context.project_id),
        errors=[_describe(error) for error in errors],
    )


def _describe(error: BaseException) -> str:
    name = type(error).__name__
    if isinstance(error, ModelHTTPError):
        return f"{name} {error.status_code} {error.model_name}"
    return name


def _usage(
    usage: RunUsage,
    messages: list[ModelMessage],
    model_name: str,
    vision_cost: Decimal = Decimal(0),
) -> ModelUsage:
    """Оценивает стоимость каждого ответа по тарифу фактического провайдера."""
    settings = get_settings()
    provider_names = (settings.llm_default_provider, settings.llm_fallback_provider)
    rates = [
        (str(provider.base_url).rstrip("/"), provider.models["main"])
        for name in provider_names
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
        cost=vision_cost + cost / 1_000_000,
    )
