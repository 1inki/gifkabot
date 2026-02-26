"""
Хэндлер входящих стикеров.

Логика изменилась:
  Раньше: получили стикер → сразу конвертируем.
  Теперь:  получили стикер → сохраняем → показываем кнопки выбора фона.
  Конвертация переехала в callbacks.py.
"""

import logging
from pathlib import Path

from aiogram import Router, types, Bot
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

from config import TEMP_DIR
from storage.cache import StickerEntry, save_sticker

router = Router()
logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────
#  Фабрика inline-клавиатуры
# ─────────────────────────────────────────────────────────

def build_bg_keyboard() -> InlineKeyboardMarkup:
    """
    Строит клавиатуру выбора фона.

    Формат callback_data:
      bg:<цвет>   — для стандартных фонов
      bg:custom   — для загрузки своего фото (Шаг 5)

    Раскладка:
      [ ⬛ Чёрный ] [ ⬜ Белый ]
      [    🖼 Загрузить свой    ]
    """
    builder = InlineKeyboardBuilder()

    builder.row(
        InlineKeyboardButton(text="⬛ Чёрный",       callback_data="bg:black"),
        InlineKeyboardButton(text="⬜ Белый",         callback_data="bg:white"),
    )
    builder.row(
        InlineKeyboardButton(text="🖼 Загрузить свой", callback_data="bg:custom"),
    )

    return builder.as_markup()


# ─────────────────────────────────────────────────────────
#  Вспомогательные функции
# ─────────────────────────────────────────────────────────

def _detect_sticker_type(sticker: types.Sticker) -> tuple[str, str]:
    """Возвращает (расширение, метка) по типу стикера."""
    if sticker.is_video:
        return ".webm", "видео"
    elif sticker.is_animated:
        return ".tgs", "вектор"
    else:
        return ".webp", "статика"


async def _download_sticker(bot: Bot, file_id: str, dest: Path) -> Path:
    """Скачивает стикер на диск. Бросает RuntimeError при ошибке."""
    try:
        file = await bot.get_file(file_id)
        await bot.download_file(file.file_path, destination=dest)

        if not dest.exists() or dest.stat().st_size == 0:
            raise RuntimeError("Файл скачался пустым")

        return dest
    except Exception as e:
        if dest.exists():
            dest.unlink()
        raise RuntimeError(f"Ошибка скачивания: {e}") from e


# ─────────────────────────────────────────────────────────
#  Хэндлер стикера
# ─────────────────────────────────────────────────────────

@router.message(lambda msg: msg.sticker is not None)
async def handle_sticker(message: types.Message, bot: Bot):
    sticker        = message.sticker
    ext, label     = _detect_sticker_type(sticker)
    uid            = message.from_user.id

    # ── Статичные стикеры не поддерживаем ──
    if ext == ".webp":
        await message.reply("⚠️ Это статичный стикер. Пришли анимированный!")
        return

    # ── Скачиваем файл ──
    filename = f"user_{uid}_{sticker.file_unique_id}{ext}"
    dest     = TEMP_DIR / filename

    status = await message.reply("⏳ Скачиваю…")

    try:
        saved_path = await _download_sticker(bot, sticker.file_id, dest)
    except RuntimeError as e:
        logger.error("Ошибка скачивания: %s", e)
        await status.edit_text(f"❌ {e}")
        return

    size_kb = saved_path.stat().st_size / 1024
    logger.info("Стикер сохранён: %s (%.1f КБ)", filename, size_kb)

    # ── Кладём в кэш, чтобы колбэк знал что обрабатывать ──
    save_sticker(uid, StickerEntry(
        file_path = saved_path,
        file_ext  = ext,
        unique_id = sticker.file_unique_id,
    ))

    # ── Показываем кнопки ──
    type_icon = "🎬" if ext == ".webm" else "✏️"
    await status.edit_text(
        f"{type_icon} *{label.capitalize()}-стикер* получен ({size_kb:.1f} КБ)\n\n"
        f"Выбери фон для конвертации:",
        parse_mode="Markdown",
        reply_markup=build_bg_keyboard(),
    )