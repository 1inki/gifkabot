"""
Обработчик inline-кнопок выбора фона.

Жизненный цикл колбэка:
  1. Пришёл callback с data="bg:black" / "bg:white" / "bg:custom"
  2. Убираем кнопки (редактируем сообщение)
  3. Пишем "⏳ Обработка..."
  4. Берём файл из кэша
  5. Запускаем конвертер (processor.py или tgs_processor.py)
  6. Отправляем готовый GIF как Animation
  7. Чистим за собой (файлы + кэш)
"""

import logging
from pathlib import Path

from aiogram import Router, types, Bot
from aiogram.types import FSInputFile, CallbackQuery

from config import TEMP_DIR
from converter.processor import convert_webm_to_gif, BgColor
from converter.tgs_processor import convert_tgs_to_gif
from storage.cache import get_sticker, delete_sticker

router = Router()
logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────
#  Вспомогательная: конвертация по типу файла
# ─────────────────────────────────────────────────────────

async def _run_conversion(
    file_path: Path,
    file_ext:  str,
    gif_path:  Path,
    bg_color:  str,
) -> Path:
    """
    Выбирает нужный конвертер в зависимости от типа стикера
    и запускает его.
    """
    if file_ext == ".webm":
        return await convert_webm_to_gif(
            input_path  = file_path,
            output_path = gif_path,
            bg_color    = BgColor(bg_color),   # "black" / "white"
        )
    elif file_ext == ".tgs":
        return await convert_tgs_to_gif(
            input_path  = file_path,
            output_path = gif_path,
            bg_color    = bg_color,
            temp_dir    = TEMP_DIR,
        )
    else:
        raise ValueError(f"Неподдерживаемый тип файла: {file_ext}")


# ─────────────────────────────────────────────────────────
#  Колбэк: ⬛ Чёрный / ⬜ Белый
# ─────────────────────────────────────────────────────────

@router.callback_query(lambda c: c.data in ("bg:black", "bg:white"))
async def callback_color_bg(call: CallbackQuery, bot: Bot):
    uid      = call.from_user.id
    bg_color = call.data.split(":")[1]           # "black" или "white"
    icon     = "⬛" if bg_color == "black" else "⬜"
    label    = "чёрный" if bg_color == "black" else "белый"

    # ── Подтверждаем нажатие (убираем «часики» на кнопке) ──
    await call.answer(f"{icon} Выбран {label} фон")

    # ── Убираем кнопки, пишем статус ──
    await call.message.edit_text(
        f"{icon} Фон: *{label}*\n"
        f"⏳ Обработка…",
        parse_mode="Markdown",
    )

    # ── Берём файл из кэша ──
    entry = get_sticker(uid)
    if entry is None:
        await call.message.edit_text(
            "❌ Стикер не найден в кэше.\n"
            "Пришли стикер заново — возможно, прошло слишком много времени."
        )
        return

    gif_path = TEMP_DIR / f"user_{uid}_{entry.unique_id}.gif"

    # ── Запускаем конвертацию ──
    try:
        result = await _run_conversion(
            file_path = entry.file_path,
            file_ext  = entry.file_ext,
            gif_path  = gif_path,
            bg_color  = bg_color,
        )
    except Exception as e:
        logger.error("Ошибка конвертации для user %d: %s", uid, e)
        await call.message.edit_text(
            f"❌ Ошибка конвертации:\n`{e}`",
            parse_mode="Markdown",
        )
        return
    finally:
        # Удаляем исходный стикер-файл в любом случае
        if entry.file_path.exists():
            entry.file_path.unlink()
        delete_sticker(uid)

    # ── Отправляем результат ──
    size_mb = result.stat().st_size / (1024 * 1024)

    await call.message.edit_text(
        f"✅ Готово! ({size_mb:.2f} МБ)\n"
        f"📤 Отправляю…"
    )

    try:
        await _send_gif(bot, call.message.chat.id, uid, result)
        # Убираем статусное сообщение после успешной отправки
        await call.message.delete()

    except Exception as e:
        logger.error("Ошибка отправки GIF: %s", e)
        await call.message.edit_text(f"❌ Не удалось отправить: {e}")
    finally:
        if gif_path.exists():
            gif_path.unlink()


# ─────────────────────────────────────────────────────────
#  Колбэк: 🖼 Загрузить свой фон
# ─────────────────────────────────────────────────────────

@router.callback_query(lambda c: c.data == "bg:custom")
async def callback_custom_bg(call: CallbackQuery):
    """
    Заглушка для кастомного фона.
    Полная реализация — в Шаге 5 (FSM + фото от пользователя).
    """
    await call.answer("🖼 Режим кастомного фона", show_alert=False)

    await call.message.edit_text(
        "🖼 *Загрузка своего фона*\n\n"
        "Эта функция будет доступна на следующем шаге.\n"
        "Пока выбери ⬛ Чёрный или ⬜ Белый фон.",
        parse_mode="Markdown",
        reply_markup=call.message.reply_markup,  # оставляем кнопки
    )


# ─────────────────────────────────────────────────────────
#  Вспомогательная: отправка GIF как Animation
# ─────────────────────────────────────────────────────────

async def _send_gif(bot: Bot, chat_id: int, uid: int, gif_path: Path) -> None:
    """
    Отправляет GIF как Animation (не как документ).

    Почему reply_animation, а не reply_document:
      - reply_document → Telegram показывает файл со скачиванием
      - reply_animation → Telegram показывает как зацикленную анимацию
        прямо в чате, без скачивания. Это то, что нам нужно.
    """
    gif_file = FSInputFile(gif_path, filename=f"sticker_{uid}.gif")

    await bot.send_animation(
        chat_id   = chat_id,
        animation = gif_file,
        caption   = "🎉 Вот твой GIF-стикер!",
    )