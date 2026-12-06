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
    if len(rounds) <= RECENT_TOOL_ROUNDS:
        return messages

    cutoff = rounds[-RECENT_TOOL_ROUNDS]
    saved: set[str] = set()
    compacted = messages.copy()
    for index in rounds[:-RECENT_TOOL_ROUNDS]:
        message = messages[index]
        assert isinstance(message, ModelRequest)
        parts = list(message.parts)
        for part_index, part in enumerate(parts):
            if not isinstance(part, ToolReturnPart) or part.outcome != "success":
                continue

            # Ошибки ProjectTools приходят как строки и сохраняются целиком.
            if part.tool_name in {"write_file", "edit_file"} and not isinstance(part.content, str):
                saved.add(part.tool_call_id)

            if isinstance(part.content, (FileText, MaterialText)) and part.tool_name in {
                "read_file",
                "read_material",
            }:
                if len(part.content.text) <= EXCERPT_CHARS:
                    continue
                metadata = part.content.model_dump(exclude={"text"})
                metadata["excerpt"] = part.content.text[:EXCERPT_CHARS]
                metadata["note"] = "Старый ответ сокращён. При необходимости перечитай источник."
                parts[part_index] = replace(part, content=metadata)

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
