"""Сокращение повторной отправки файлов в пределах одного прогона."""

from dataclasses import dataclass, field, replace

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models import ModelRequestContext

from app.modules.agent.contract import RunRequest
from app.modules.projects.tools import FileText, MaterialText, TemplateGuide

RECENT_TOOL_ROUNDS = 2
COMPACT_THRESHOLD = 320
SAVED_PAYLOAD = "[Правка уже сохранена. Актуальный текст можно прочитать через read_file.]"


def _covered(previous: FileText | MaterialText, latest: FileText | MaterialText | None) -> bool:
    """Сравниваем только диапазоны одного пути с одинаковым началом."""
    if isinstance(previous, MaterialText) and isinstance(latest, MaterialText):
        return previous.total == latest.total and latest.text.startswith(previous.text)
    if isinstance(previous, FileText) and isinstance(latest, FileText):
        return (
            previous.version == latest.version
            and previous.total_lines == latest.total_lines
            and previous.end_line <= latest.end_line
            and latest.text.startswith(previous.text)
        )
    return False


def compact_file_history(
    messages: list[ModelMessage], *, guide: TemplateGuide | None = None
) -> list[ModelMessage]:
    """Сохранить связки вызовов и результатов, сокращая только устаревшие данные файлов."""
    rounds = [
        index
        for index, message in enumerate(messages)
        if isinstance(message, ModelRequest)
        and any(isinstance(part, ToolReturnPart) for part in message.parts)
    ]
    cutoff = rounds[-RECENT_TOOL_ROUNDS] if len(rounds) > RECENT_TOOL_ROUNDS else 0
    # Провайдер может повторить идентификатор в следующем ответе.
    calls = {
        (i, part.tool_call_id): part
        for i, response in enumerate(messages)
        if isinstance(response, ModelResponse)
        for part in response.parts
        if isinstance(part, ToolCallPart) and part.tool_name in {"read_file", "read_material"}
    }
    reads: dict[tuple[str, str, int], FileText | MaterialText] = {}
    latest_guide: TemplateGuide | None = None
    saved: set[tuple[int, str]] = set()
    compacted = messages.copy()
    for index in reversed(rounds):
        message = messages[index]
        assert isinstance(message, ModelRequest)
        parts = list(message.parts)
        for part_index in reversed(range(len(parts))):
            part = parts[part_index]
            if not isinstance(part, ToolReturnPart) or part.outcome != "success":
                continue

            # Ошибки ProjectTools приходят как строки и сохраняются целиком.
            if part.tool_name in {"write_file", "edit_file"} and not isinstance(part.content, str):
                if index < cutoff:
                    saved.add((index - 1, part.tool_call_id))
            content = part.content
            if isinstance(content, TemplateGuide):
                if content == latest_guide:
                    parts[part_index] = replace(
                        part,
                        content="Сведения о шаблоне есть в следующем ответе get_template_guide.",
                    )
                elif content == guide:
                    # Правила и макросы есть в инструкциях. Оставляем связи id с файлами
                    # и ключей полей со значениями, которых в инструкциях нет.
                    parts[part_index] = replace(
                        part,
                        content=content.model_dump(
                            include={
                                "slug": True,
                                "sections": {"__all__": {"id", "file"}},
                                "fields": {"__all__": {"key", "macro", "value"}},
                            }
                        ),
                    )
                latest_guide = content
                continue
            call = calls.get((index - 1, part.tool_call_id))
            if call is None or not isinstance(content, (FileText, MaterialText)):
                continue
            path = call.args_as_dict().get("path")
            if not isinstance(path, str) or len(content.text) <= COMPACT_THRESHOLD:
                continue
            start = content.start_line if isinstance(content, FileText) else content.offset
            key = (part.tool_name, path, start)
            duplicate = _covered(content, reads.get(key))
            if duplicate:
                metadata = content.model_dump(exclude={"text"})
                metadata["note"] = "См. следующее чтение этого диапазона."
                parts[part_index] = replace(part, content=metadata)
            else:
                reads[key] = content
        if parts != message.parts:
            compacted[index] = replace(message, parts=parts)

    for index, message in enumerate(messages[:cutoff]):
        if not isinstance(message, ModelResponse):
            continue
        result_parts = list(message.parts)
        for part_index, part in enumerate(result_parts):
            if not isinstance(part, ToolCallPart) or (index, part.tool_call_id) not in saved:
                continue
            args = part.args_as_dict()
            reduced = {
                name: SAVED_PAYLOAD
                if name in {"content", "old", "new"}
                and isinstance(value, str)
                and len(value) > COMPACT_THRESHOLD
                else value
                for name, value in args.items()
            }
            if reduced != args:
                result_parts[part_index] = replace(part, args=reduced)
        compacted[index] = replace(message, parts=result_parts)

    return compacted


@dataclass(kw_only=True)
class CompactFileHistory(AbstractCapability[RunRequest]):
    """Сокращает копию истории для модели, сохраняя исходные сообщения для учёта."""

    guide: TemplateGuide | None = field(default=None, repr=False)

    async def before_model_request(
        self, ctx: RunContext[RunRequest], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        return replace(
            request_context,
            messages=compact_file_history(request_context.messages, guide=self.guide),
        )
