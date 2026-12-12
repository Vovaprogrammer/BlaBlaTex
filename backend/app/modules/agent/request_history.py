"""Сокращение повторной отправки файлов в пределах одного прогона."""

from dataclasses import replace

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
from app.modules.projects.tools import FileText, MaterialText

RECENT_TOOL_ROUNDS = 2
EXCERPT_CHARS = 320
SAVED_PAYLOAD = "[Правка уже сохранена. Актуальный текст можно прочитать через read_file.]"


def compact_file_history(messages: list[ModelMessage]) -> list[ModelMessage]:
    """Сохранить связки вызовов и результатов, сокращая только устаревшие данные файлов."""
    rounds = [
        index
        for index, message in enumerate(messages)
        if isinstance(message, ModelRequest)
        and any(isinstance(part, ToolReturnPart) for part in message.parts)
    ]
    cutoff = rounds[-RECENT_TOOL_ROUNDS] if len(rounds) > RECENT_TOOL_ROUNDS else 0
    calls = {
        part.tool_call_id: part
        for response in messages
        if isinstance(response, ModelResponse)
        for part in response.parts
        if isinstance(part, ToolCallPart) and part.tool_name in {"read_file", "read_material"}
    }
    reads: dict[tuple[str, str, int], FileText | MaterialText] = {}
    saved: set[str] = set()
    later_write = False
    compacted = messages.copy()
    for index in reversed(rounds):
        message = messages[index]
        assert isinstance(message, ModelRequest)
        parts = list(message.parts)
        write_in_round = False
        for part_index in reversed(range(len(parts))):
            part = parts[part_index]
            if not isinstance(part, ToolReturnPart) or part.outcome != "success":
                continue

            # Ошибки ProjectTools приходят как строки и сохраняются целиком.
            if part.tool_name in {"write_file", "edit_file"} and not isinstance(part.content, str):
                write_in_round = True
                if index < cutoff:
                    saved.add(part.tool_call_id)
            content = part.content
            call = calls.get(part.tool_call_id)
            if call is None or not isinstance(content, (FileText, MaterialText)):
                continue
            path = call.args_as_dict().get("path")
            if not isinstance(path, str) or len(content.text) <= EXCERPT_CHARS:
                continue
            start = content.start_line if isinstance(content, FileText) else content.offset
            key = (part.tool_name, path, start)
            duplicate = reads.get(key) == content
            if duplicate or (later_write and index < cutoff):
                metadata = content.model_dump(exclude={"text"})
                metadata["excerpt"] = content.text[:EXCERPT_CHARS]
                metadata["note"] = (
                    "Полный ответ уже есть в более свежем результате того же чтения."
                    if duplicate
                    else "Старый ответ сокращён. При необходимости перечитай источник."
                )
                parts[part_index] = replace(part, content=metadata)
            else:
                reads[key] = content
        later_write |= write_in_round
        if parts != message.parts:
            compacted[index] = replace(message, parts=parts)

    for index, message in enumerate(messages[:cutoff]):
        if not isinstance(message, ModelResponse):
            continue
        result_parts = list(message.parts)
        for part_index, part in enumerate(result_parts):
            if not isinstance(part, ToolCallPart) or part.tool_call_id not in saved:
                continue
            args = part.args_as_dict()
            reduced = {
                name: SAVED_PAYLOAD
                if name in {"content", "old", "new"}
                and isinstance(value, str)
                and len(value) > EXCERPT_CHARS
                else value
                for name, value in args.items()
            }
            if reduced != args:
                result_parts[part_index] = replace(part, args=reduced)
        compacted[index] = replace(message, parts=result_parts)

    return compacted


class CompactFileHistory(AbstractCapability[RunRequest]):
    """Сокращает копию истории для модели, сохраняя исходные сообщения для учёта."""

    async def before_model_request(
        self, ctx: RunContext[RunRequest], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        return replace(request_context, messages=compact_file_history(request_context.messages))
