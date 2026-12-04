"""Последовательный прогон подтверждённого плана отчёта."""

import asyncio
import json
from contextlib import suppress
from dataclasses import replace
from typing import TYPE_CHECKING, Protocol, runtime_checkable
from uuid import uuid4

from app.modules.agent.contract import HistoryMessage, RunRequest, RunResult, RunStatus
from app.modules.agent.fix_loop import MAX_FAILED_BUILDS, FixLoopStopped
from app.modules.agent.prompt_loader import render_section_repair, render_section_request
from app.modules.agent.section_materials import SectionMaterials
from app.modules.checks.schemas import CheckResult
from app.modules.projects.tools import BuildResult, ToolError

if TYPE_CHECKING:
    from app.modules.agent.runner import RunState


@runtime_checkable
class _ReportChecks(Protocol):
    """Внутренняя способность инструмента проверять обязательные разделы отчёта."""

    async def run_report_checks(self) -> CheckResult: ...


async def run_sections(request: RunRequest, state: "RunState") -> RunResult:
    """Генерирует разделы и исправляет сборку в рамках общего бюджета прогона."""
    from app.modules.agent.runner import _run_single, _usage

    assert request.plan is not None
    chunks: list[str] = []
    status = "done"
    error = None
    last_request = replace(request, plan=None, tools=SectionMaterials(request.tools, []))
    if request.cancel.is_set():
        return RunResult(
            status="cancelled", text="", usage=_usage(state.usage, state.messages, state.model)
        )
    if not request.plan.sections:
        return RunResult(
            status="failed",
            text="",
            error="В плане нет разделов.",
            usage=_usage(state.usage, state.messages, state.model),
        )
    try:
        guide = await request.tools.get_template_guide()
    except ToolError as exc:
        return RunResult(
            status="failed",
            text="",
            error=exc.message,
            usage=_usage(state.usage, state.messages, state.model),
        )
    template_sections = {section.id: section for section in guide.sections}
    for section in request.plan.sections:
        if request.cancel.is_set():
            status = "cancelled"
            break
        template_section = template_sections.get(section.section_id)
        if template_section is None:
            status, error = "failed", "Раздел плана отсутствует в шаблоне."
            break
        if not template_section.required and not section.materials and not section.note.strip():
            continue
        section_data = section.model_dump()
        section_data["template"] = template_section.model_dump()
        message = render_section_request(json.dumps(section_data, ensure_ascii=False))
        last_request = replace(
            request,
            plan=None,
            tools=SectionMaterials(request.tools, section.materials),
            history=[*request.history, HistoryMessage(role="user", text=message)],
        )
        result = await _run_single(last_request, state)
        chunks.append(result.text)
        if result.status != "done":
            status, error = result.status, result.error
            break
        status, error = await _compile_with_repair(last_request, state, chunks)
        if status != "done":
            break
    if status == "done":
        status, error = await _compile_with_repair(last_request, state, chunks)
    if status == "done":
        status, error = await _run_final_checks(request, chunks)
    return RunResult(
        status=status,
        text="".join(chunks),
        error=error,
        usage=_usage(state.usage, state.messages, state.model),
    )


async def _run_final_checks(
    request: RunRequest,
    chunks: list[str],
) -> tuple[RunStatus, str | None]:
    """Выполняет заключительные проверки после последней успешной сборки."""
    if request.cancel.is_set():
        return "cancelled", None
    call_id = str(uuid4())
    await request.events.tool_call(call_id, "run_checks", "Проверка отчёта")
    if request.cancel.is_set():
        await request.events.tool_result(call_id, False, "Прогон отменён.")
        return "cancelled", None
    extended_checks = isinstance(request.tools, _ReportChecks)
    if extended_checks:
        task = asyncio.create_task(request.tools.run_report_checks())
    else:
        task = asyncio.create_task(request.tools.run_checks())
    cancel = asyncio.create_task(request.cancel.wait())
    try:
        done, _ = await asyncio.wait({task, cancel}, return_when=asyncio.FIRST_COMPLETED)
        if cancel in done and request.cancel.is_set():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            await request.events.tool_result(call_id, False, "Прогон отменён.")
            return "cancelled", None
        try:
            checks = task.result()
        except ToolError as exc:
            await request.events.tool_result(call_id, False, exc.message)
            return "failed", exc.message
        if request.cancel.is_set():
            await request.events.tool_result(call_id, False, "Прогон отменён.")
            return "cancelled", None
        findings = checks.findings
        error_count = checks.errors_count
        await request.events.tool_result(call_id, True, "Проверки выполнены")
        summary = f"\nПроверки: ошибок — {error_count}, предупреждений — {checks.warnings_count}."
        if not checks.pdf_checked:
            summary += " Проверки PDF ещё не завершены."
        if not extended_checks:
            summary += (
                " Проверка обязательных разделов не гарантирована этим инструментом; "
                "проверьте их вручную."
            )
        if error_count:
            details = []
            for finding in (item for item in findings if item.level == "error"):
                if len(details) == 5:
                    break
                location = finding.file or finding.field or finding.place
                if finding.line is not None:
                    location += f":{finding.line}"
                details.append(f"{location}: {finding.message}")
            if details:
                summary += "\nОшибки проверки:\n" + "\n".join(f"- {item}" for item in details)
            if error_count > len(details):
                summary += f"\nДругих ошибок: {error_count - len(details)}."
        summary += (
            " Полнота отчёта и соответствие материалам автоматически не подтверждены; "
            "проверьте их перед сдачей."
        )
        chunks.append(summary)
        await request.events.delta(summary)
        if error_count:
            return "failed", "Проверки обнаружили ошибки. Исправьте их и повторите прогон."
        return "done", None
    finally:
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        cancel.cancel()
        with suppress(asyncio.CancelledError):
            await cancel


async def _compile_with_repair(
    request: RunRequest, state: "RunState", chunks: list[str]
) -> tuple[RunStatus, str | None]:
    """Сборка и ограниченное число сессий исправления с общей политикой A2.2."""
    from app.modules.agent.runner import _run_single

    # Помимо числа ошибок ограничиваем и сессии модели: она может сама вызвать compile
    # с успехом, сбросив FixLoop, а затем снова сломать проект перед возвратом.
    for attempt in range(MAX_FAILED_BUILDS + 1):
        if request.cancel.is_set():
            return "cancelled", None
        result = state.pending_build
        state.pending_build = None
        if result is None:
            try:
                result = await _compile(request, state)
            except FixLoopStopped as exc:
                return "failed", str(exc)
            except ToolError as exc:
                return "failed", exc.message
        if result is None:
            return "cancelled", None
        if result.status == "ok":
            return "done", None
        if result.status == "timeout":
            return (
                "failed",
                "Сборка ещё выполняется. Дождитесь её завершения и проверьте результат.",
            )
        if attempt == MAX_FAILED_BUILDS:
            return "failed", "Не удалось собрать отчёт. Достигнут предел попыток исправления."
        errors = [error.model_dump() for error in result.errors if error.severity == "error"][:5]
        diagnostic = json.dumps({"status": result.status, "errors": errors}, ensure_ascii=False)
        prompt = render_section_repair(diagnostic)
        repair_request = replace(
            request,
            history=[*request.history, HistoryMessage(role="user", text=prompt)],
        )
        response = await _run_single(repair_request, state)
        chunks.append(response.text)
        if response.status != "done":
            return response.status, response.error
    raise AssertionError("Недостижимый конец цикла исправления")


async def _compile(request: RunRequest, state: "RunState") -> BuildResult | None:
    """Обязательная сборка через общую с инструментом политику и события."""
    if request.cancel.is_set():
        return None
    call_id = str(uuid4())
    await request.events.tool_call(call_id, "compile", "Сборка PDF")
    if request.cancel.is_set():
        await request.events.tool_result(call_id, False, "Прогон отменён.")
        return None
    task = asyncio.create_task(request.tools.compile())
    cancel = asyncio.create_task(request.cancel.wait())
    try:
        done, _ = await asyncio.wait({task, cancel}, return_when=asyncio.FIRST_COMPLETED)
        if cancel in done and request.cancel.is_set():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            await request.events.tool_result(call_id, False, "Прогон отменён.")
            return None
        try:
            result = task.result()
        except ToolError as exc:
            await request.events.tool_result(call_id, False, exc.message)
            raise
        await request.events.tool_result(
            call_id, result.status == "ok", "Готово" if result.status == "ok" else "Ошибка сборки"
        )
        state.fix_loop.check(result)
        return result
    finally:
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        cancel.cancel()
        with suppress(asyncio.CancelledError):
            await cancel
