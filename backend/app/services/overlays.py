"""Текст-оверлеи сцен → фильтры drawtext (ТЗ 2.1 п.4).

Соответствие интерфейсу дословное: позиции, стили и анимации здесь те же, что
рисует предпросмотр в редакторе (`frontend/src/components/editor/VideoPreview.tsx`),
чтобы смонтированный ролик совпадал с тем, что видел пользователь.

Текст передаётся в ffmpeg через `textfile=`, а не `text=`: так кириллица,
кавычки, проценты и переводы строк не ломают фильтр-цепочку.
"""

import os
from dataclasses import dataclass
from pathlib import Path

from app.services.ffmpeg import IG_HEIGHT, IG_WIDTH, escape_path

# Длительность появления — та же, что в CSS-анимациях предпросмотра.
ANIMATION_SEC = 0.5
# Сдвиг для slide-анимаций: в макете 28px на ширине 300px, здесь та же доля.
SLIDE_PX = 100
# Ступени zoom: drawtext не умеет анимировать fontsize, поэтому масштаб
# набирается тремя кадрами-ступенями (0.82 → 0.91 → 1.0, как в CSS).
ZOOM_STEPS = (0.82, 0.91, 1.0)
TYPEWRITER_MAX_CHARS = 60

FONT_SIZE_FIRST = 76
FONT_SIZE_REST = 64
LINE_SPACING = 1.28
BORDER_WIDTH = 6

# «Стиль N» из редактора: цвет первой строки и остальных.
STYLES: dict[str, tuple[str, str]] = {
    "Стиль 1": ("white", "0xFACC15"),
    "Стиль 2": ("white", "white"),
    "Стиль 3": ("0xA78BFA", "white"),
}
DEFAULT_STYLE = STYLES["Стиль 1"]

_FONT_CANDIDATES = (
    "C:/Windows/Fonts/arial.ttf",
    "C:/Windows/Fonts/segoeui.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
)


def find_font() -> str | None:
    """Шрифт с кириллицей: FONT_PATH из окружения или системный."""
    env_font = os.getenv("FONT_PATH", "").strip()
    candidates = (env_font, *_FONT_CANDIDATES) if env_font else _FONT_CANDIDATES
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    return None


@dataclass(slots=True)
class Overlay:
    """Одна надпись: текст сцены со временем показа и оформлением."""

    text: str
    start: float
    end: float
    position: str = "bottom"
    style: str = "Стиль 1"
    animation: str = "fade"


def overlays_from_scenes(scenes: list[dict]) -> list[Overlay]:
    """Сцены проекта → надписи. Сцены без текста пропускаем."""
    result: list[Overlay] = []
    for scene in scenes:
        text = (scene.get("text") or "").strip()
        if not text or scene.get("type") == "video_only":
            continue
        start = float(scene.get("startSec", scene.get("start_sec", 0)) or 0)
        end = float(scene.get("endSec", scene.get("end_sec", 0)) or 0)
        if end <= start:
            continue
        result.append(
            Overlay(
                text=text,
                start=start,
                end=end,
                position=scene.get("position") or "bottom",
                style=scene.get("style") or "Стиль 1",
                animation=scene.get("animation") or "fade",
            )
        )
    return result


def _line_positions(line_count: int, position: str) -> list[float]:
    """Вертикальные координаты строк блока — те же доли, что в предпросмотре
    (top — 14% сверху, bottom — 18% снизу, center — по центру)."""
    heights = [FONT_SIZE_FIRST if i == 0 else FONT_SIZE_REST for i in range(line_count)]
    steps = [h * LINE_SPACING for h in heights]
    block = sum(steps)

    if position == "top":
        top = IG_HEIGHT * 0.14
    elif position == "center":
        top = (IG_HEIGHT - block) / 2
    else:
        top = IG_HEIGHT - IG_HEIGHT * 0.18 - block

    tops: list[float] = []
    cursor = max(top, 0.0)
    for step in steps:
        tops.append(cursor)
        cursor += step
    return tops


def _fade_alpha(start: float, duration: float = ANIMATION_SEC) -> str:
    """Прозрачность 0→1 за `duration` после появления."""
    return f"if(lt(t-{start:.3f},{duration}),max(0\\,(t-{start:.3f})/{duration}),1)"


def _write_text(workdir: Path, name: str, text: str) -> str:
    path = workdir / f"{name}.txt"
    path.write_text(text, encoding="utf-8")
    return escape_path(path)


def _drawtext(
    *,
    font: str | None,
    textfile: str,
    color: str,
    size: float,
    x_expr: str,
    y_expr: str,
    enable: str,
    alpha: str | None = None,
) -> str:
    parts = [
        f"textfile='{textfile}'",
        f"fontcolor={color}",
        # Без этого drawtext прогоняет текст через своё раскрытие, и одинокий
        # «%» («Скидка 20%») глотает надпись целиком: ffmpeg возвращает 0, а в
        # кадре пусто. Переменные {{var}} подставляет templating до ffmpeg,
        # поэтому раскрытие нам не нужно вовсе.
        "expansion=none",
        f"fontsize={size:.0f}",
        f"borderw={BORDER_WIDTH}",
        "bordercolor=black@0.85",
        f"x={x_expr}",
        f"y={y_expr}",
        f"enable='{enable}'",
    ]
    if font:
        parts.insert(0, f"fontfile='{escape_path(font)}'")
    if alpha:
        parts.append(f"alpha='{alpha}'")
    return "drawtext=" + ":".join(parts)


def build_overlay_filters(overlays: list[Overlay], workdir: Path) -> list[str]:
    """Собрать фильтры drawtext для всех надписей.

    Файлы с текстом кладутся в `workdir` — их удаляет вызывающий код вместе с
    остальными промежуточными файлами.
    """
    font = find_font()
    workdir.mkdir(parents=True, exist_ok=True)
    filters: list[str] = []

    for index, overlay in enumerate(overlays):
        lines = [line for line in overlay.text.splitlines() if line.strip()]
        if not lines:
            continue
        first_color, rest_color = STYLES.get(overlay.style, DEFAULT_STYLE)
        tops = _line_positions(len(lines), overlay.position)
        window = f"between(t,{overlay.start:.3f},{overlay.end:.3f})"

        for line_index, line in enumerate(lines):
            color = first_color if line_index == 0 else rest_color
            size = FONT_SIZE_FIRST if line_index == 0 else FONT_SIZE_REST
            top = tops[line_index]
            name = f"ov{index}_{line_index}"

            filters.extend(
                _line_filters(
                    overlay=overlay,
                    font=font,
                    workdir=workdir,
                    name=name,
                    line=line,
                    color=color,
                    size=size,
                    top=top,
                    window=window,
                )
            )

    return filters


def _line_filters(
    *,
    overlay: Overlay,
    font: str | None,
    workdir: Path,
    name: str,
    line: str,
    color: str,
    size: float,
    top: float,
    window: str,
) -> list[str]:
    start = overlay.start
    centered_x = "(w-text_w)/2"

    if overlay.animation == "typewriter" and len(line) <= TYPEWRITER_MAX_CHARS:
        return _typewriter_filters(
            font=font, workdir=workdir, name=name, line=line, color=color,
            size=size, top=top, start=start, end=overlay.end,
        )

    if overlay.animation == "zoom":
        return _zoom_filters(
            font=font, workdir=workdir, name=name, line=line, color=color,
            size=size, top=top, start=start, end=overlay.end, window=window,
        )

    textfile = _write_text(workdir, name, line)
    alpha: str | None = None
    x_expr, y_expr = centered_x, f"{top:.0f}"

    if overlay.animation == "fade" or overlay.animation == "typewriter":
        alpha = _fade_alpha(start)
    elif overlay.animation == "slide_left":
        alpha = _fade_alpha(start)
        # Заезд справа: смещение SLIDE_PX гаснет за ANIMATION_SEC.
        x_expr = (
            f"(w-text_w)/2+{SLIDE_PX}*max(0\\,1-(t-{start:.3f})/{ANIMATION_SEC})"
        )
    elif overlay.animation == "slide_up":
        alpha = _fade_alpha(start)
        y_expr = f"{top:.0f}+{SLIDE_PX}*max(0\\,1-(t-{start:.3f})/{ANIMATION_SEC})"

    return [
        _drawtext(
            font=font, textfile=textfile, color=color, size=size,
            x_expr=x_expr, y_expr=y_expr, enable=window, alpha=alpha,
        )
    ]


def _zoom_filters(
    *,
    font: str | None,
    workdir: Path,
    name: str,
    line: str,
    color: str,
    size: float,
    top: float,
    start: float,
    end: float,
    window: str,
) -> list[str]:
    """Масштаб ступенями: fontsize в drawtext статичен, поэтому появление
    рисуется тремя перекрывающимися надписями разного размера."""
    textfile = _write_text(workdir, name, line)
    step = ANIMATION_SEC / len(ZOOM_STEPS)
    filters: list[str] = []

    for index, scale in enumerate(ZOOM_STEPS):
        step_start = start + index * step
        last = index == len(ZOOM_STEPS) - 1
        step_end = end if last else min(start + (index + 1) * step, end)
        if step_end <= step_start:
            continue
        scaled = size * scale
        # Ступени меньшего размера выравниваем по центру строки.
        offset = (size - scaled) * 0.5
        filters.append(
            _drawtext(
                font=font, textfile=textfile, color=color, size=scaled,
                x_expr="(w-text_w)/2", y_expr=f"{top + offset:.0f}",
                enable=f"between(t,{step_start:.3f},{step_end:.3f})",
                alpha=_fade_alpha(start, step) if index == 0 else None,
            )
        )
    return filters


def _typewriter_filters(
    *,
    font: str | None,
    workdir: Path,
    name: str,
    line: str,
    color: str,
    size: float,
    top: float,
    start: float,
    end: float,
) -> list[str]:
    """Посимвольный набор: на каждый префикс — своя надпись со своим окном."""
    total = min(len(line) * 0.045, 1.2)
    per_char = total / len(line)
    filters: list[str] = []

    for index in range(1, len(line) + 1):
        prefix = line[:index]
        if not prefix.strip():
            continue
        char_start = start + (index - 1) * per_char
        char_end = end if index == len(line) else start + index * per_char
        if char_end <= char_start:
            continue
        textfile = _write_text(workdir, f"{name}_{index}", prefix)
        filters.append(
            _drawtext(
                font=font, textfile=textfile, color=color, size=size,
                x_expr="(w-text_w)/2", y_expr=f"{top:.0f}",
                enable=f"between(t,{char_start:.3f},{char_end:.3f})",
            )
        )
    return filters
