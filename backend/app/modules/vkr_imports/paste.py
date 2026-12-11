"""Обычная вставка: абзацы, списки и простые таблицы из табуляции."""

import re
from itertools import groupby
from typing import Literal

from pydantic import JsonValue

from app.modules.vkr_imports.converter import ConvertedDocx

_MARKER = re.compile(r"^\s*(?:([-*•])\s+|([1-9]\d{0,5})[.)]\s+)(.+)")


def _paragraph(text: str, kind: Literal["Para", "Plain"] = "Para") -> JsonValue:
    return {"t": kind, "c": [{"t": "Str", "c": text}]}


def _table(rows: list[list[str]]) -> JsonValue:
    attributes: list[JsonValue] = ["", [], []]
    columns: list[JsonValue] = [[{"t": "AlignDefault"}, {"t": "ColWidthDefault"}] for _ in rows[0]]
    cells: list[JsonValue] = [
        [
            attributes,
            [
                [attributes, {"t": "AlignDefault"}, 1, 1, [_paragraph(cell, "Plain")]]
                for cell in row
            ],
        ]
        for row in rows
    ]
    return {
        "t": "Table",
        "c": [
            attributes,
            [None, []],
            columns,
            [attributes, []],
            [[attributes, 0, [], cells]],
            [attributes, []],
        ],
    }


def _line_kind(item: tuple[str, re.Match[str] | None]) -> str:
    _, match = item
    if match is None:
        return "paragraph"
    return "ordered" if match[2] is not None else "bullet"


def _prose_blocks(lines: list[str]) -> list[JsonValue]:
    blocks: list[JsonValue] = []
    matches = ((line, _MARKER.match(line)) for line in lines)
    for kind, group in groupby(matches, key=_line_kind):
        if kind == "paragraph":
            blocks.append(_paragraph(" ".join(line.strip() for line, _ in group)))
            continue
        items = [match for _, match in group if match is not None]
        contents: list[JsonValue] = [[_paragraph(match[3], "Plain")] for match in items]
        if kind == "ordered":
            contents = [[int(items[0][2]), {"t": "Decimal"}, {"t": "Period"}], contents]
        tag = "OrderedList" if kind == "ordered" else "BulletList"
        blocks.append({"t": tag, "c": contents})
    return blocks


def blocks_from_text(text: str) -> ConvertedDocx:
    """Распознаёт только недвусмысленные блоки. Содержимое блоков остаётся обычным текстом."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    blocks: list[JsonValue] = []
    for chunk in re.split(r"\n[ \t]*\n", normalized):
        lines = [line for line in chunk.split("\n") if line.strip()]
        if not lines:
            continue
        rows = [line.split("\t") for line in lines]
        if (
            len(rows) > 1
            and 2 <= len(rows[0]) <= 10
            and all(len(row) == len(rows[0]) for row in rows)
        ):
            blocks.append(_table(rows))
            continue
        blocks.extend(_prose_blocks(lines))
    return ConvertedDocx(blocks=blocks)
