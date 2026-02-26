"""
Конвертер векторных стикеров .tgs → .gif

Что такое .tgs:
  Это обычный gzip-архив, внутри которого лежит JSON-файл
  в формате Lottie (библиотека Adobe для After Effects-анимаций).

  .tgs = gzip( lottie.json )

Цепочка конвертации:
  .tgs → распаковка gzip → Lottie JSON
       → rlottie рендер  → PNG-кадры
       → FFmpeg сборка   → .gif (через тот же processor.py)

Про rlottie:
  Samsung rlottie — это официальный C++ рендерер Lottie,
  который Telegram использует внутри своих приложений.
  rlottie-python — Python-биндинги к нему.
  Это гарантирует 100% совместимость с Telegram-стикерами.
"""

import asyncio
import gzip
import json
import logging
import shutil
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────
#  КОНСТАНТЫ
# ─────────────────────────────────────────────────────────
STICKER_SIZE  = 512   # Размер выходного кадра
OUTPUT_FPS    = 30    # TGS стикеры обычно 30 fps (у webm был 25)
FRAME_FORMAT  = "png" # Промежуточный формат кадров


# ─────────────────────────────────────────────────────────
#  ШАГ 1: Распаковка .tgs
# ─────────────────────────────────────────────────────────

def decompress_tgs(tgs_path: Path) -> dict:
    """
    Распаковывает .tgs файл и возвращает Lottie JSON как словарь.

    .tgs — это gzip-архив с JSON внутри. Просто распаковываем.
    """
    try:
        with gzip.open(tgs_path, "rb") as f:
            raw = f.read()

        data = json.loads(raw.decode("utf-8"))
        logger.debug(
            "TGS распакован: %d байт JSON, v=%s, fr=%s, op=%s",
            len(raw),
            data.get("v", "?"),    # версия Lottie
            data.get("fr", "?"),   # frame rate
            data.get("op", "?"),   # последний кадр
        )
        return data

    except gzip.BadGzipFile as e:
        raise ValueError(f"Файл не является валидным .tgs (gzip): {e}") from e
    except json.JSONDecodeError as e:
        raise ValueError(f"Внутри .tgs некорректный JSON: {e}") from e


def get_animation_info(lottie_data: dict) -> tuple[float, int, int]:
    """
    Извлекает из Lottie JSON:
      - fps (frame rate)
      - total_frames (количество кадров)
      - duration_ms (длительность в миллисекундах)

    Возвращает: (fps, total_frames, duration_ms)
    """
    fps          = float(lottie_data.get("fr", 30))
    in_point     = float(lottie_data.get("ip", 0))
    out_point    = float(lottie_data.get("op", 0))
    total_frames = int(out_point - in_point)

    if total_frames <= 0:
        raise ValueError(
            f"Некорректное количество кадров: {total_frames}. "
            f"ip={in_point}, op={out_point}"
        )

    duration_ms = int((total_frames / fps) * 1000)
    return fps, total_frames, duration_ms


# ─────────────────────────────────────────────────────────
#  ШАГ 2А: Рендер через rlottie-python (приоритетный)
# ─────────────────────────────────────────────────────────

async def render_with_rlottie(
    tgs_path: Path,
    frames_dir: Path,
    size: int = STICKER_SIZE,
) -> tuple[int, float]:
    """
    Рендерит кадры .tgs файла через rlottie-python.

    rlottie — это тот же движок, что использует сам Telegram.
    Рендерит в RGBA-буфер → сохраняем как PNG с прозрачностью.

    Возвращает: (total_frames, fps)

    Важно: PIL/Pillow нужен для сохранения RGBA-буфера в PNG.
    pip install Pillow
    """
    try:
        import rlottie_python as rl
        from PIL import Image
    except ImportError as e:
        raise ImportError(
            f"Не хватает библиотек для rlottie: {e}\n"
            f"Установи: pip install rlottie-python Pillow"
        ) from e

    frames_dir.mkdir(parents=True, exist_ok=True)

    # ── Запускаем рендер в отдельном потоке (он синхронный) ──
    def _render_sync() -> tuple[int, float]:
        # Загружаем анимацию
        anim = rl.LottieAnimation.from_tgs(str(tgs_path))

        total_frames = anim.lottie_animation_get_totalframe()
        fps = anim.lottie_animation_get_framerate()

        logger.info(
            "rlottie: %d кадров, %.1f fps, размер %dx%d",
            total_frames, fps, size, size
        )

        # Рендерим каждый кадр
        for frame_idx in range(total_frames):
            # render_pillow_frame возвращает PIL.Image (RGBA)
            img = anim.render_pillow_frame(
                frame_num=frame_idx,
                buffer_size=(size, size),
            )

            frame_path = frames_dir / f"frame_{frame_idx:04d}.png"
            img.save(frame_path, "PNG")

            # Логируем прогресс каждые 10 кадров
            if frame_idx % 10 == 0:
                logger.debug("Рендер кадра %d/%d", frame_idx, total_frames)

        return total_frames, fps

    # Запускаем синхронный рендер в thread pool, не блокируя event loop
    loop = asyncio.get_event_loop()
    total_frames, fps = await loop.run_in_executor(None, _render_sync)

    logger.info("✅ rlottie рендер завершён: %d кадров в %s", total_frames, frames_dir)
    return total_frames, fps


# ─────────────────────────────────────────────────────────
#  ШАГ 2Б: Резервный рендер через библиотеку lottie
# ─────────────────────────────────────────────────────────

async def render_with_lottie_lib(
    tgs_path: Path,
    frames_dir: Path,
    size: int = STICKER_SIZE,
) -> tuple[int, float]:
    """
    Резервный рендер через чистую Python-библиотеку lottie.
    Медленнее rlottie в ~5-10 раз, но не требует C++-зависимостей.

    pip install lottie cairosvg
    """
    try:
        import lottie
        from lottie.exporters import export_image
        from lottie.parsers.tgs import parse_tgs
    except ImportError as e:
        raise ImportError(
            f"Не хватает библиотеки lottie: {e}\n"
            f"Установи: pip install lottie"
        ) from e

    frames_dir.mkdir(parents=True, exist_ok=True)

    def _render_sync() -> tuple[int, float]:
        # Парсим .tgs напрямую (библиотека умеет gzip сама)
        animation = parse_tgs(str(tgs_path))

        fps          = animation.frame_rate
        total_frames = int(animation.out_point - animation.in_point)

        logger.info(
            "lottie-lib: %d кадров, %.1f fps",
            total_frames, fps
        )

        for frame_idx in range(total_frames):
            frame_path = frames_dir / f"frame_{frame_idx:04d}.png"

            export_image(
                animation,
                str(frame_path),
                frame=frame_idx,
                width=size,
                height=size,
            )

            if frame_idx % 10 == 0:
                logger.debug("Рендер кадра %d/%d", frame_idx, total_frames)

        return total_frames, fps

    loop = asyncio.get_event_loop()
    total_frames, fps = await loop.run_in_executor(None, _render_sync)

    logger.info("✅ lottie-lib рендер завершён: %d кадров", total_frames)
    return total_frames, fps


# ─────────────────────────────────────────────────────────
#  ШАГ 3: Сборка GIF из PNG-кадров через FFmpeg
# ─────────────────────────────────────────────────────────

async def frames_to_gif(
    frames_dir: Path,
    output_path: Path,
    fps: float,
    bg_color: str = "black",
) -> Path:
    """
    Собирает PNG-кадры (с прозрачностью) в GIF через FFmpeg.

    Логика:
      [0:v] = PNG-последовательность (RGBA, прозрачный фон)
      [1:v] = Виртуальный цветной фон 512x512
      overlay + palettegen + paletteuse = Качественный GIF

    Порядок входов здесь обратный: сначала фон, потом кадры!
      [0:v] = фон (нижний слой)
      [1:v] = PNG кадры (верхний слой, с прозрачностью)
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise FileNotFoundError("FFmpeg не найден в системе")

    # Паттерн для PNG-последовательности
    frames_pattern = str(frames_dir / "frame_%04d.png")

    filter_complex = (
        # Фон + PNG-кадры → накладываем по центру
        f"[0:v][1:v] overlay=(W-w)/2:(H-h)/2:shortest=1 [composed];"

        # FPS, масштаб, разделяем поток
        f"[composed] fps={fps:.2f},"
        f"scale={STICKER_SIZE}:-1:flags=lanczos,"
        f"split [s0][s1];"

        # Двухпроходная палитра
        f"[s0] palettegen=max_colors=256:stats_mode=full [pal];"
        f"[s1][pal] paletteuse=dither=sierra2_4a"
    )

    cmd = [
        ffmpeg, "-y",

        # ── Вход 0: Виртуальный фон ──
        "-f", "lavfi",
        "-i", (
            f"color=c={bg_color}"
            f":s={STICKER_SIZE}x{STICKER_SIZE}"
            f":r={fps:.2f}"
        ),

        # ── Вход 1: PNG-последовательность ──
        "-framerate", str(fps),
        "-i", frames_pattern,

        # ── Фильтры ──
        "-filter_complex", filter_complex,

        # ── Выход ──
        "-loop", "0",
        str(output_path),
    ]

    logger.info("FFmpeg: сборка GIF из PNG кадров...")
    logger.debug("Команда: %s", " ".join(cmd))

    process = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    stdout, stderr = await process.communicate()

    if process.returncode != 0:
        error_log = stderr.decode("utf-8", errors="replace")
        logger.error("FFmpeg ошибка:\n%s", error_log[-800:])
        raise RuntimeError(
            f"FFmpeg завершился с ошибкой (код {process.returncode}).\n"
            f"{error_log[-500:]}"
        )

    if not output_path.exists() or output_path.stat().st_size == 0:
        raise RuntimeError("FFmpeg отработал, но GIF файл пуст или не создан")

    size_mb = output_path.stat().st_size / (1024 * 1024)
    logger.info("✅ GIF собран: %s (%.2f МБ)", output_path.name, size_mb)
    return output_path


# ─────────────────────────────────────────────────────────
#  ГЛАВНАЯ ФУНКЦИЯ: Полная цепочка TGS → GIF
# ─────────────────────────────────────────────────────────

async def convert_tgs_to_gif(
    input_path: Path,
    output_path: Optional[Path] = None,
    bg_color: str = "black",
    temp_dir: Optional[Path] = None,
) -> Path:
    """
    Полная цепочка конвертации .tgs → .gif

    Аргументы:
        input_path  — путь к .tgs файлу
        output_path — путь для .gif (если None — рядом с исходником)
        bg_color    — "black" или "white"
        temp_dir    — папка для временных кадров

    Порядок попыток рендера:
        1. rlottie-python (быстро, точно)
        2. lottie (медленно, но работает без C++)
    """

    # ── Валидация ──
    if not input_path.exists():
        raise FileNotFoundError(f"Файл не найден: {input_path}")

    if input_path.suffix.lower() != ".tgs":
        raise ValueError(f"Ожидался .tgs, получен: {input_path.suffix}")

    # ── Проверяем, что внутри действительно Lottie JSON ──
    lottie_data = decompress_tgs(input_path)  # бросит ValueError если нет
    fps_native, total_frames, duration_ms = get_animation_info(lottie_data)

    logger.info(
        "TGS: %d кадров, %.1f fps, длительность %d мс",
        total_frames, fps_native, duration_ms
    )

    # ── Путь для GIF ──
    if output_path is None:
        output_path = input_path.with_suffix(".gif")

    # ── Папка для кадров ──
    uid_part = input_path.stem  # уникальное имя без расширения
    frames_dir = (temp_dir or input_path.parent) / f"frames_{uid_part}"

    try:
        # ── Рендер кадров (пробуем по очереди) ──
        total, fps = await _try_render(input_path, frames_dir)

        # Проверяем что кадры реально нарисовались
        frames = sorted(frames_dir.glob("frame_*.png"))
        if not frames:
            raise RuntimeError("Рендер завершился, но кадры не созданы")

        logger.info("Кадров на диске: %d", len(frames))

        # ── Сборка GIF через FFmpeg ──
        result = await frames_to_gif(
            frames_dir=frames_dir,
            output_path=output_path,
            fps=fps,
            bg_color=bg_color,
        )

    finally:
        # ── Удаляем временные PNG-кадры ──
        if frames_dir.exists():
            shutil.rmtree(frames_dir, ignore_errors=True)
            logger.debug("Временные кадры удалены: %s", frames_dir)

    return result


async def _try_render(
    tgs_path: Path,
    frames_dir: Path,
) -> tuple[int, float]:
    """
    Пробует рендеры по очереди: сначала rlottie, потом lottie-lib.
    Возвращает (total_frames, fps) от того, кто сработал.
    """

    # ── Попытка 1: rlottie-python ──
    try:
        logger.info("Попытка рендера через rlottie-python...")
        return await render_with_rlottie(tgs_path, frames_dir)

    except ImportError:
        logger.warning("rlottie-python не установлен, пробуем lottie-lib...")
    except Exception as e:
        logger.warning("rlottie-python упал: %s. Пробуем запасной вариант...", e)
        # Чистим частично созданные кадры перед второй попыткой
        if frames_dir.exists():
            shutil.rmtree(frames_dir, ignore_errors=True)

    # ── Попытка 2: lottie-lib ──
    try:
        logger.info("Попытка рендера через lottie-lib...")
        return await render_with_lottie_lib(tgs_path, frames_dir)

    except ImportError:
        raise ImportError(
            "Ни один рендерер не установлен!\n"
            "Установи один из:\n"
            "  pip install rlottie-python Pillow   ← рекомендуется\n"
            "  pip install lottie                  ← запасной"
        )
    except Exception as e:
        raise RuntimeError(f"Оба рендерера не сработали. Последняя ошибка: {e}") from e