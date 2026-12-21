"""Постраничная выдача снимков длинных JSON-ответов MCP."""

import json
from collections import OrderedDict
from uuid import uuid4

from blablatex_mcp.local_files import InputError

# Приблизительный бюджет в 5 тыс. токенов, учитывающий UTF-8 и JSON-экранирование.
MAX_RESPONSE_BYTES = 16_000
MAX_CACHED_RESULTS = 16


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class ResultPages:
    """Хранит последние длинные ответы только в памяти локального MCP-процесса."""

    def __init__(self) -> None:
        self._results: OrderedDict[str, str] = OrderedDict()

    def encode(self, value: object) -> str:
        text = _json(value)
        if len(text.encode("utf-8")) <= MAX_RESPONSE_BYTES:
            return text

        result_id = uuid4().hex
        self._results[result_id] = text
        if len(self._results) > MAX_CACHED_RESULTS:
            self._results.popitem(last=False)
        return self.page(result_id, 0)

    def page(self, result_id: str, offset: int) -> str:
        text = self._results.get(result_id)
        if text is None:
            raise InputError(
                "Результат недоступен. Возможно, MCP-сервер перезапущен или снимок вытеснен"
            )
        if not 0 <= offset < len(text):
            raise InputError("Смещение за пределами результата")
        self._results.move_to_end(result_id)

        def encode_page(size: int) -> str:
            end = offset + size
            next_offset = end if end < len(text) else None
            return _json(
                {
                    "result_id": result_id,
                    "offset": offset,
                    "next_offset": next_offset,
                    "truncated": next_offset is not None,
                    "content": text[offset:end],
                }
            )

        low, high = 1, min(len(text) - offset, MAX_RESPONSE_BYTES)
        while low < high:
            size = (low + high + 1) // 2
            if len(encode_page(size).encode("utf-8")) <= MAX_RESPONSE_BYTES:
                low = size
            else:
                high = size - 1
        return encode_page(low)
