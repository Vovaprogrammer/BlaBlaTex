"""Инструменты PydanticAI поверх проектных сервисов."""

import inspect
from collections.abc import Awaitable, Callable
from functools import wraps

from pydantic_ai import Agent, RunContext

from app.modules.agent.contract import RunRequest
from app.modules.agent.fix_loop import FixLoop, FixLoopStopped
from app.modules.agent.vision import VisionCosts
from app.modules.checks.schemas import CheckResult
from app.modules.projects.tools import (
    DEFAULT_MATERIAL_LIMIT,
    DEFAULT_MAX_RESULTS,
    BuildResult,
    ToolError,
    invalid_argument,
)


async def _call[T](
    ctx: RunContext[RunRequest],
    operation: Callable[[], Awaitable[T]],
    summary: str,
) -> T | str:
    name, call_id = ctx.tool_name, ctx.tool_call_id
    if name is None or call_id is None:
        raise RuntimeError("В контексте инструмента отсутствуют имя или идентификатор вызова")
    if ctx.deps.cancel.is_set():
        return "Прогон отменён."
    await ctx.deps.events.tool_call(call_id, name, summary)
    if ctx.deps.cancel.is_set():
        await ctx.deps.events.tool_result(call_id, False, "Прогон отменён.")
        return "Прогон отменён."
    try:
        result = await operation()
    except ToolError as error:
        await ctx.deps.events.tool_result(call_id, False, error.message)
        return error.message
    except FixLoopStopped as error:
        await ctx.deps.events.tool_result(call_id, False, str(error))
        raise
    if isinstance(result, BuildResult) and result.status != "ok":
        summary = "Время ожидания сборки истекло" if result.status == "timeout" else "Ошибка сборки"
        await ctx.deps.events.tool_result(call_id, False, summary)
        return result
    summary = "Готово"
    if isinstance(result, CheckResult):
        empty = sum(item.check == "section-empty" for item in result.findings)
        if empty:
            summary = f"Отчёт не заполнен. Пустых или отсутствующих обязательных разделов: {empty}."
    await ctx.deps.events.tool_result(call_id, True, summary)
    return result


async def _read_file(
    ctx: RunContext[RunRequest], path: str, start_line: int | None, end_line: int | None
) -> object:
    """У DOCX в материалах доступен извлечённый текст, а не строки исходного файла."""
    if path.startswith("materials/") and path.lower().endswith(".docx"):
        if start_line is not None or end_line is not None:
            raise invalid_argument(
                "Для DOCX вызови read_material с тем же путём. "
                "Используй offset и limit в символах вместо номеров строк.",
            )
        return await ctx.deps.tools.read_material(path)
    return await ctx.deps.tools.read_file(path, start_line, end_line)


def _ignore_extra_arguments(
    function: Callable[..., Awaitable[object]],
) -> Callable[..., Awaitable[object]]:
    """Пропускает неизвестные аргументы до вызова, сохраняя проверку известных."""
    signature = inspect.signature(function)
    parameters = list(signature.parameters.values())
    allowed = {parameter.name for parameter in parameters[1:]}

    @wraps(function)
    async def wrapped(ctx: RunContext[RunRequest], /, **arguments: object) -> object:
        return await function(
            ctx, **{key: value for key, value in arguments.items() if key in allowed}
        )

    # PydanticAI строит схему по сигнатуре; неизвестные поля разрешает **extra.
    extra = inspect.Parameter("_extra", inspect.Parameter.VAR_KEYWORD, annotation=object)
    wrapped.__annotations__ = {**wrapped.__annotations__, "_extra": object}
    wrapped.__signature__ = signature.replace(parameters=[*parameters, extra])
    return wrapped


def register_tools(
    agent: Agent[RunRequest, str],
    *,
    fix_loop: FixLoop | None = None,
    on_compile: Callable[[BuildResult], None] | None = None,
    on_mutation: Callable[[], None] | None = None,
) -> VisionCosts:
    costs = VisionCosts()
    fix_loop = fix_loop if fix_loop is not None else FixLoop()

    @agent.tool
    @_ignore_extra_arguments
    async def list_files(ctx: RunContext[RunRequest]) -> object:
        """Показать дерево файлов и папок проекта."""
        return await _call(ctx, ctx.deps.tools.list_files, "Список файлов")

    @agent.tool
    @_ignore_extra_arguments
    async def read_file(
        ctx: RunContext[RunRequest],
        path: str,
        start_line: int | None = None,
        end_line: int | None = None,
    ) -> object:
        """Прочитать текст файла по пути от корня. Номера строк начинаются с 1."""
        return await _call(
            ctx, lambda: _read_file(ctx, path, start_line, end_line), f"Чтение {path}"
        )

    @agent.tool
    @_ignore_extra_arguments
    async def search(
        ctx: RunContext[RunRequest], query: str, max_results: int = DEFAULT_MAX_RESULTS
    ) -> object:
        """Найти строки текстовых файлов по подстроке без учёта регистра."""
        return await _call(
            ctx, lambda: ctx.deps.tools.search(query, max_results), "Поиск по файлам"
        )

    @agent.tool(sequential=True)
    @_ignore_extra_arguments
    async def write_file(ctx: RunContext[RunRequest], path: str, content: str) -> object:
        """Создать текстовый файл или записать в него полное содержимое."""

        async def write() -> object:
            result = await ctx.deps.tools.write_file(path, content)
            if on_mutation is not None:
                on_mutation()
            return result

        return await _call(ctx, write, f"Запись {path}")

    @agent.tool(sequential=True)
    @_ignore_extra_arguments
    async def edit_file(ctx: RunContext[RunRequest], path: str, old: str, new: str) -> object:
        """Заменить точный фрагмент old на new. Фрагмент должен встречаться ровно один раз."""

        async def edit() -> object:
            result = await ctx.deps.tools.edit_file(path, old, new)
            if on_mutation is not None:
                on_mutation()
            return result

        return await _call(ctx, edit, f"Правка {path}")

    @agent.tool(sequential=True)
    @_ignore_extra_arguments
    async def delete_file(ctx: RunContext[RunRequest], path: str) -> object:
        """Удалить файл или папку со всем её содержимым."""

        async def delete() -> None:
            await ctx.deps.tools.delete_file(path)
            if on_mutation is not None:
                on_mutation()

        return await _call(ctx, delete, f"Удаление {path}")

    @agent.tool(sequential=True)
    @_ignore_extra_arguments
    async def compile(ctx: RunContext[RunRequest]) -> object:
        """Собрать отчёт в PDF и вернуть статус сборки и диагностику."""

        async def build() -> BuildResult:
            result = await ctx.deps.tools.compile()
            if on_compile is not None:
                on_compile(result)
            if result.status == "timeout":
                raise FixLoopStopped(
                    "Сборка ещё выполняется. Дождитесь её завершения и проверьте результат."
                )
            fix_loop.check(result)
            return result.model_copy(
                update={
                    "errors": [error for error in result.errors if error.severity == "error"][:5]
                }
            )

        return await _call(ctx, build, "Сборка PDF")

    @agent.tool(sequential=True)
    @_ignore_extra_arguments
    async def run_checks(ctx: RunContext[RunRequest]) -> object:
        """Проверить отчёт и получить находки и состояние проверки PDF."""
        return await _call(ctx, ctx.deps.tools.run_checks, "Проверка отчёта")

    @agent.tool
    @_ignore_extra_arguments
    async def list_materials(ctx: RunContext[RunRequest]) -> object:
        """Показать загруженные материалы и готовность извлечённого текста."""
        return await _call(ctx, ctx.deps.tools.list_materials, "Список материалов")

    @agent.tool
    @_ignore_extra_arguments
    async def read_material(
        ctx: RunContext[RunRequest], path: str, offset: int = 0, limit: int = DEFAULT_MATERIAL_LIMIT
    ) -> object:
        """Прочитать извлечённый текст материала. Смещение и лимит задаются в символах."""
        return await _call(
            ctx, lambda: ctx.deps.tools.read_material(path, offset, limit), f"Материал {path}"
        )

    @agent.tool(sequential=True)
    @_ignore_extra_arguments
    async def get_image(ctx: RunContext[RunRequest], path: str) -> str:
        """Получить текстовое описание загруженного изображения PNG или JPEG."""
        return await _call(ctx, lambda: costs.read(ctx, path), f"Изображение {path}")

    @agent.tool
    @_ignore_extra_arguments
    async def get_template_guide(ctx: RunContext[RunRequest]) -> object:
        """Получить разделы, правила, поля и макросы текущего шаблона."""
        return await _call(ctx, ctx.deps.tools.get_template_guide, "Руководство по шаблону")

    @agent.tool
    @_ignore_extra_arguments
    async def get_profile(ctx: RunContext[RunRequest]) -> object:
        """Получить учебный профиль владельца проекта."""
        return await _call(ctx, ctx.deps.tools.get_profile, "Учебный профиль")

    return costs
