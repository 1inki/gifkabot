"""
Конвертер видео-стикеров (.webm) в GIF через FFmpeg.

Принцип работы (двухпроходный рендеринг):
──────────────────────────────────────────

  Проход 1 — Генерация палитры:
  ┌──────────┐    ┌─────────┐    ┌──────────────┐    ┌─────────┐
  │ color_bg  │───▶│ overlay │───▶│ fps + scale  │───▶│ palette │
  │ 512x512   │    │         │    │   + split    │    │  .png   │
  ├──────────┤    │         │    └──────────────┘    └─────────┘
  │ sticker   │───▶│         │
  │ .webm     │    └─────────┘
  └──────────┘

  Проход 2 — Рендеринг GIF с палитрой:
  ┌──────────┐    ┌─────────┐    ┌──────────────┐    ┌─────────┐
  │ color_bg  │───▶│ overlay │───▶│ fps + scale  │───▶│  .gif   │
  │ 512x512   │    │         │    │ + paletteuse │    │  выход  │
  ├──────────┤    │         │    └──────────────┘    └─────────┘
  │ sticker   │───▶│         │
  │ .webm     │    └─────────┘
  └──────────┘

Зачем два прохода?
  GIF поддерживает только 256 цветов на кадр.
  palettegen анализирует ВСЁ видео и выбирает лучшие 256 цветов.
  paletteuse применяет эту палитру — результат без зерна и артефактов.
"""

import asyncio
import logging
import shutil
from enum import Enum
from pathlib import Path

logger = logging.getLogger(__name__)


# ─── Допустимые цвета фона ───
class BgColor(str, Enum):
    BLACK = "black"
    WHITE = "white"


# ─── Параметры рендеринга ───
STICKER_SIZE = 512      # Telegram-стикеры — 512x512
OUTPUT_FPS = 25         # Частота кадров GIF
SCALE_FLAGS = "lanczos" # Лучший алгоритм масштабирования


def _check_ffmpeg() -> str:
    """Проверяет, что FFmpeg установлен, и возвращает путь к нему."""
    ffmpeg_path = shutil.which("ffmpeg")
    if not ffmpeg_path:
        raise FileNotFoundError(
            "FFmpeg не найден! Установи его:\n"
            "  Ubuntu/Debian: sudo apt install ffmpeg\n"
            "  macOS:         brew install ffmpeg\n"
            "  Windows:       https://ffmpeg.org/download.html"
        )
    return ffmpeg_path


def _build_ffmpeg_command(
    input_path: Path,
    output_path: Path,
    bg_color: BgColor,
) -> list[str]:
    """
    Собирает команду FFmpeg для конвертации .webm → .gif.

    Итоговая команда выглядит примерно так:

    ffmpeg -y
      -f lavfi -i color=c=black:s=512x512:d=10,format=rgba   ← фон
      -c:v libvpx-vp9 -i sticker.webm                        ← стикер
      -filter_complex "
        [0:v][1:v] overlay=(W-w)/2:(H-h)/2:shortest=1 [comp];
        [comp] fps=25,scale=512:-1:flags=lanczos,
               split [s0][s1];
        [s0] palettegen=max_colors=256:stats_mode=full [pal];
        [s1][pal] paletteuse=dither=sierra2_4a
      "
      -loop 0 output.gif
    """
    ffmpeg = _check_ffmpeg()

    # ── Размер и длительность фона ──
    size = f"{STICKER_SIZE}x{STICKER_SIZE}"
    # Фон делаем с запасом 10 сек (shortest=1 обрежет по стикеру)
    bg_duration = 10

    # ── Фильтр-граф (самое важное) ──
    filter_complex = (
        # Шаг 1: Наложить стикер по центру фона
        f"[0:v][1:v] overlay=(W-w)/2:(H-h)/2:shortest=1 [composed];"

        # Шаг 2: Привести к нужному FPS, масштабировать, разделить поток на два
        f"[composed] fps={OUTPUT_FPS},"
        f"scale={STICKER_SIZE}:-1:flags={SCALE_FLAGS},"
        f"split [s0][s1];"

        # Шаг 3: Первая копия → генерация палитры
        f"[s0] palettegen=max_colors=256:stats_mode=full [pal];"

        # Шаг 4: Вторая копия + палитра → финальный GIF
        f"[s1][pal] paletteuse=dither=sierra2_4a"
    )

    cmd = [
        ffmpeg,
        "-y",  # перезаписывать без вопросов

        # ── Вход 0: Фоновый слой (виртуальный) ──
        "-f", "lavfi",
        "-i", (
            f"color=c={bg_color.value}"
            f":s={size}"
            f":d={bg_duration},"
            f"format=rgba"
        ),

        # ── Вход 1: Стикер (.webm с альфа-каналом) ──
        "-c:v", "libvpx-vp9",
        "-i", str(input_path),

        # ── Фильтры ──
        "-filter_complex", filter_complex,

        # ── Настройки выхода ──
        "-loop", "0",  # 0 = бесконечный цикл GIF

        # ── Выходной файл ──
        str(output_path),
    ]

    return cmd


async def convert_webm_to_gif(
    input_path: Path,
    output_path: Path | None = None,
    bg_color: BgColor = BgColor.BLACK,
) -> Path:
    """
    Конвертирует .webm видео-стикер в .gif с цветным фоном.

    Аргументы:
        input_path  — путь к .webm файлу
        output_path — путь для .gif (если None — рядом с исходником)
        bg_color    — цвет фона: BgColor.BLACK или BgColor.WHITE

    Возвращает:
        Path к готовому .gif файлу

    Исключения:
        FileNotFoundError — если FFmpeg не установлен или файл не найден
        ValueError        — если входной файл не .webm
        RuntimeError      — если FFmpeg упал с ошибкой
    """

    # ── Валидация входных данных ──
    if not input_path.exists():
        raise FileNotFoundError(f"Файл не найден: {input_path}")

    if input_path.suffix.lower() != ".webm":
        raise ValueError(
            f"Ожидался .webm, получен {input_path.suffix}. "
            f"Для .tgs нужна отдельная конвертация через Lottie."
        )

    # ── Путь выхода по умолчанию ──
    if output_path is None:
        output_path = input_path.with_suffix(".gif")

    # ── Собираем команду ──
    cmd = _build_ffmpeg_command(input_path, output_path, bg_color)

    logger.info("Запуск FFmpeg:\n  %s", " ".join(cmd))

    # ── Запускаем асинхронно (не блокируем event loop) ──
    process = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    stdout, stderr = await process.communicate()

    # ── Проверяем результат ──
    if process.returncode != 0:
        error_log = stderr.decode("utf-8", errors="replace")
        logger.error("FFmpeg ошибка (код %d):\n%s", process.returncode, error_log)
        raise RuntimeError(
            f"FFmpeg завершился с ошибкой (код {process.returncode}).\n"
            f"Последние строки:\n{error_log[-500:]}"
        )

    # ── Проверяем, что файл создался ──
    if not output_path.exists() or output_path.stat().st_size == 0:
        raise RuntimeError("FFmpeg отработал, но выходной файл пуст или не создан")

    size_mb = output_path.stat().st_size / (1024 * 1024)
    logger.info("✅ GIF готов: %s (%.2f МБ)", output_path.name, size_mb)

    return output_path