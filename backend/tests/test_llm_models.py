"""Фабрика и переключение моделей: только тестовые модели, сеть запрещена."""

from collections.abc import AsyncIterator

import pytest
from pydantic import SecretStr, ValidationError
from pydantic_ai import Agent, models
from pydantic_ai.exceptions import ModelHTTPError, ModelRequestTimeout, ModelTimeoutError
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel as PydanticTestModel

from app.core.config import LLMModelSettings, LLMProviderSettings, ModelRole, Settings
from app.modules.agent import models as factory


@pytest.fixture
def configured(monkeypatch: pytest.MonkeyPatch) -> Settings:
    providers = {
        name: LLMProviderSettings(
            base_url=f"https://{name}.example.invalid/v1",
            api_key=SecretStr(f"synthetic-{name}"),
            models={
                role: LLMModelSettings(name=f"{name}-{role}", input_price=0, output_price=0)
                for role in ("main", "fast", "vision")
            },
            timeout=7,
        )
        for name in ("primary", "backup")
    }
    settings = Settings(
        _env_file=None,
        llm_providers=providers,
        llm_default_provider="primary",
        llm_fallback_provider="backup",
    )
    monkeypatch.setattr(factory, "get_settings", lambda: settings)
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", False)
    return settings


@pytest.mark.parametrize("role", ["main", "fast", "vision"])
async def test_factory_selects_roles_and_limits(configured: Settings, role: ModelRole) -> None:
    async with factory.get_model(role) as model:
        assert isinstance(model, FallbackModel)
        for candidate, name in zip(model.models, ("primary", "backup"), strict=True):
            assert candidate.model_name == f"{name}-{role}"
            assert candidate.base_url == f"https://{name}.example.invalid/v1/"
            assert candidate.settings == {
                "timeout": 7,
                "first_event_timeout": 7,
                "request_timeout": 900,
                "max_retries": 0,
            }
            assert candidate.provider.client.api_key == f"synthetic-{name}"
            assert f"synthetic-{name}" not in repr(model)
    assert all(candidate.provider.client.is_closed() for candidate in model.models)


async def test_openrouter_reasoning_budget_applies_only_to_configured_role(
    configured: Settings,
) -> None:
    primary = configured.llm_providers["primary"]
    model_settings = primary.models["main"].model_copy(
        update={"openrouter_reasoning_max_tokens": 1024}
    )
    role_settings = {**primary.models, "main": model_settings}
    with pytest.raises(ValidationError, match="openrouter_reasoning_max_tokens"):
        LLMProviderSettings(
            base_url=primary.base_url, api_key=primary.api_key, models=role_settings
        )
    configured.llm_providers["primary"] = LLMProviderSettings(
        base_url="https://openrouter.ai/api/v1",
        api_key=primary.api_key,
        models=role_settings,
    )

    async with factory.get_model("main") as main, factory.get_model("vision") as vision:
        assert isinstance(main, FallbackModel)
        assert main.models[0].settings["extra_body"] == {"reasoning": {"max_tokens": 1024}}
        assert "extra_body" not in main.models[1].settings
        assert isinstance(vision, FallbackModel)
        assert "extra_body" not in vision.models[0].settings


async def test_user_key_is_isolated_and_service_key_unchanged(configured: Settings) -> None:
    async with factory.get_model("main", SecretStr("synthetic-user")) as model:
        assert not isinstance(model, FallbackModel)
        assert model.provider.client.api_key == "synthetic-user"
        assert "synthetic-user" not in repr(model)
    assert configured.llm_providers["primary"].api_key.get_secret_value() == "synthetic-primary"
    configured.llm_fallback_provider = None
    async with factory.get_model("main") as model:
        assert model.provider.client.api_key == "synthetic-primary"


@pytest.mark.parametrize("missing", ["provider", "key"])
def test_missing_configuration_is_clear(configured: Settings, missing: str) -> None:
    if missing == "provider":
        configured.llm_default_provider = None
    else:
        configured.llm_providers["primary"].api_key = SecretStr("")
    with pytest.raises(ValueError, match="LLM"):
        factory.get_model("main")


@pytest.mark.parametrize(
    ("error", "fallback"),
    [(ModelHTTPError(code, "primary"), code >= 500) for code in (400, 401, 403, 429, 500, 503, 599)]
    + [(ModelTimeoutError("primary", "таймаут"), True), (ModelRequestTimeout("primary", 7), True)],
)
@pytest.mark.parametrize("stream", [False, True])
async def test_fallback_policy(
    configured: Settings,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    fallback: bool,
    stream: bool,
) -> None:
    def fail(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise error

    async def fail_stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        raise error
        yield ""  # Делает функцию асинхронным генератором, до вывода дело не доходит.

    backup = PydanticTestModel(custom_output_text="Ответ резервной модели")

    def build(provider: LLMProviderSettings, role: ModelRole, key: SecretStr) -> Model:
        return (
            FunctionModel(fail, stream_function=fail_stream)
            if provider is configured.llm_providers["primary"]
            else backup
        )

    monkeypatch.setattr(factory, "_provider_model", build)

    async def run() -> str:
        async with Agent(factory.get_model("main")) as agent:
            if stream:
                async with agent.run_stream("Проверка переключения") as result:
                    return await result.get_output()
            return (await agent.run("Проверка переключения")).output

    if fallback:
        assert await run() == "Ответ резервной модели"
    else:
        with pytest.raises(type(error)):
            await run()
        assert backup.last_model_request_parameters is None


@pytest.mark.parametrize("scenario", ["regular", "first", "deadline", "midstream"])
async def test_stream_deadlines_and_no_fallback_after_first_event(scenario: str) -> None:
    import asyncio

    closed = False
    backup_calls = 0

    async def primary(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        nonlocal closed
        try:
            if scenario == "first":
                await asyncio.sleep(0.15)
            yield "Начало "
            if scenario == "midstream":
                raise ModelHTTPError(500, "primary")
            for _ in range(5):
                await asyncio.sleep(0.02)
                yield "часть "
        finally:
            closed = True

    async def backup(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        nonlocal backup_calls
        backup_calls += 1
        yield "резерв"

    settings = {
        "timeout": 0.05,
        "first_event_timeout": 0.05,
        "request_timeout": 0.07 if scenario == "deadline" else 1.0,
    }
    first = FunctionModel(stream_function=primary, settings=settings)
    second = FunctionModel(stream_function=backup)
    model = FallbackModel(first, second, fallback_on=factory._should_fallback)
    output = ""
    failure: Exception | None = None
    async with Agent(model) as agent:
        try:
            async with agent.run_stream("тест") as result:
                async for text in result.stream_text(delta=True, debounce_by=None):
                    output += text
        except (ModelHTTPError, ModelRequestTimeout) as exc:
            failure = exc
            if scenario not in {"midstream", "deadline"}:
                raise
    assert closed
    if scenario == "first":
        assert output == "резерв" and backup_calls == 1
    elif scenario == "regular":
        assert output == "Начало " + "часть " * 5 and backup_calls == 0
    else:
        assert output.startswith("Начало ") and backup_calls == 0
        expected = ModelRequestTimeout if scenario == "deadline" else ModelHTTPError
        assert isinstance(failure, expected)


async def test_factory_applies_read_timeout_and_closes_interrupted_stream(
    configured: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    from uuid import uuid4

    import httpx2 as httpx
    import structlog
    from pydantic_ai.providers.openai import OpenAIProvider

    from app.modules.agent import runner
    from app.modules.agent.contract import HistoryMessage, RunRequest
    from app.modules.projects.tools import ToolContext
    from tests.fake_project_tools import FakeProjectTools
    from tests.fake_run_events import FakeRunEvents

    requests: list[httpx.Request] = []
    streams: list[httpx.AsyncByteStream] = []

    class InterruptedStream(httpx.AsyncByteStream):
        closed = False

        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield (
                b'data: {"id":"test","object":"chat.completion.chunk",'
                b'"created":1,"model":"primary-main","choices":[{"index":0,'
                b'"delta":{"content":"Hello"},"finish_reason":null}]}\n\n'
            )
            yield (
                b'data: {"id":"test","object":"chat.completion.chunk",'
                b'"created":1,"model":"primary-main","choices":[],"usage":'
                b'{"prompt_tokens":11,"completion_tokens":3,"total_tokens":14}}\n\n'
            )
            raise httpx.ReadTimeout("чувствительный текст таймаута")

        async def aclose(self) -> None:
            self.closed = True

    async def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        stream = InterruptedStream()
        streams.append(stream)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream)

    def provider(base_url: str, api_key: str) -> OpenAIProvider:
        return OpenAIProvider(
            base_url=base_url,
            api_key=api_key,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
        )

    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    monkeypatch.setattr(factory, "OpenAIProvider", provider)
    events = FakeRunEvents()
    request = RunRequest(
        uuid4(),
        [HistoryMessage(role="user", text="тест")],
        ToolContext(uuid4(), uuid4(), "ai", None),
        FakeProjectTools(),
        events,
        asyncio.Event(),
        200_000,
    )
    with structlog.testing.capture_logs() as logs:
        result = await runner.run_agent(request)
    assert (result.status, result.error, result.text) == ("failed", runner.MODEL_ERROR, "Hello")
    assert events.text == "Hello"
    assert "чувствительный текст таймаута" not in repr(logs)
    assert any(log.get("errors") == ["ModelTimeoutError"] for log in logs)
    assert (result.usage.tokens_in, result.usage.tokens_out) == (11, 3)
    assert len(requests) == 1
    assert requests[0].extensions["timeout"]["read"] == 7
    assert all(isinstance(stream, InterruptedStream) and stream.closed for stream in streams)


async def test_run_token_limit_accumulates_controlled_responses(
    configured: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    import json
    from uuid import uuid4

    import httpx2 as httpx
    from pydantic_ai.providers.openai import OpenAIProvider

    from app.modules.agent import runner
    from app.modules.agent.contract import HistoryMessage, RunRequest
    from app.modules.projects.tools import ToolContext
    from tests.fake_project_tools import FakeProjectTools
    from tests.fake_run_events import FakeRunEvents

    calls = 0

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        base = {
            "id": f"test{calls}",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "primary-main",
        }
        chunks = [
            {
                **base,
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": f"tool{calls}",
                                    "type": "function",
                                    "function": {"name": "list_files", "arguments": "{}"},
                                }
                            ]
                        },
                        "finish_reason": None,
                    }
                ],
            },
            {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
            {
                **base,
                "choices": [],
                "usage": {"prompt_tokens": 40, "completion_tokens": 20, "total_tokens": 60},
            },
        ]
        body = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    def provider(base_url: str, api_key: str) -> OpenAIProvider:
        return OpenAIProvider(
            base_url=base_url,
            api_key=api_key,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
        )

    configured.llm_fallback_provider = None
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    monkeypatch.setattr(factory, "OpenAIProvider", provider)
    request = RunRequest(
        uuid4(),
        [HistoryMessage(role="user", text="тест")],
        ToolContext(uuid4(), uuid4(), "ai", None),
        FakeProjectTools(),
        FakeRunEvents(),
        asyncio.Event(),
        100,
    )
    result = await runner.run_agent(request)
    assert calls == 2
    assert result.status == "failed"
    assert result.error == runner.LIMIT_ERROR + runner.LIMIT_CONTINUATION
    assert (result.usage.tokens_in, result.usage.tokens_out) == (80, 40)
