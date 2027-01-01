"""Настройки сервиса компиляции из окружения контейнера."""

import os


def compiler_slots() -> int:
    """Лимит общих слотов для сборки и сравнения документов (§9.7)."""
    value = os.environ.get("COMPILER_SLOTS") or "2"
    if value not in {"1", "2", "3", "4"}:
        raise ValueError("COMPILER_SLOTS должен быть целым числом от 1 до 4")
    return int(value)
