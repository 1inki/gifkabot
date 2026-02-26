"""
Простое in-memory хранилище.

Зачем нужно:
  Пользователь прислал стикер → бот показал кнопки.
  Пользователь нажал кнопку → бот должен вспомнить,
  какой файл обрабатывать.

  Храним: user_id → { путь к файлу, тип (.webm/.tgs) }

Почему не база данных:
  Стикер живёт в кэше только пока идёт выбор фона.
  Это временные данные — словарь в памяти идеален.
  На Шаге 5 (FSM + фото-фон) добавим персистентное хранилище.
"""

from pathlib import Path
from dataclasses import dataclass
from typing import Optional


@dataclass
class StickerEntry:
    """Одна запись в кэше: что сохранено для конкретного пользователя."""
    file_path: Path          # Путь к скачанному файлу
    file_ext:  str           # ".webm" или ".tgs"
    unique_id: str           # file_unique_id из Telegram


# ─── Глобальный словарь: user_id (int) → StickerEntry ───
_cache: dict[int, StickerEntry] = {}


def save_sticker(user_id: int, entry: StickerEntry) -> None:
    """Сохраняет запись о стикере для пользователя."""
    _cache[user_id] = entry


def get_sticker(user_id: int) -> Optional[StickerEntry]:
    """Возвращает запись или None, если её нет."""
    return _cache.get(user_id)


def delete_sticker(user_id: int) -> None:
    """Удаляет запись из кэша (вызывать после конвертации)."""
    _cache.pop(user_id, None)