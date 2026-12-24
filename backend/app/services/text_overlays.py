"""Текстовые оверлеи базового маршрута: угловые плашки и нижняя треть.

Отдельный модуль, а не расширение `overlays.py`. Тот обслуживает полный
монтаж: надписи там привязаны к сценам, тайминг им переписывает
`_remap_overlays` по границам фрагмента, позиций три (`top`/`center`/`bottom`)
и по горизонтали всё всегда по центру. Здесь семантика другая — независимое
окно показа, девять зон, подложка и пресеты, — и смешивать их значило бы
ломать полный маршрут ради нового.

Текст подаётся в ffmpeg через `textfile=`, как и в `overlays.py`: так
кириллица, кавычки, проценты и переводы строк не разваливают фильтр-цепочку.
Подложка рисуется не отдельным `drawbox`, а встроенным в `drawtext`
`box=1` — он сам подгоняется под ширину текста, которую на момент сборки
фильтра мы не знаем.
"""

from dataclasses import dataclass, replace
from pathlib import Path

from app.services.ffmpeg import IG_HEIGHT, IG_WIDTH, escape_path
from app.services.overlays import find_font

# Отступ от краёв кадра. Снизу больше, чем сверху: там Instagram рисует
# подпись, аватар и кнопки — текст, прижатый к низу, уезжает под интерфейс.
MARGIN_X = round(IG_WIDTH * 0.10)
MARGIN_TOP = round(IG_HEIGHT * 0.14)
MARGIN_BOTTOM = round(IG_HEIGHT * 0.20)

# Длительность появления и исчезновения — единственная анимация этого этапа.
FADE_SEC = 0.5

# Множитель высоты строки: drawtext считает `text_h` по глифам, а нам нужна
# высота блока до рендера, чтобы вычислить зону.
LINE_HEIGHT = 1.2
# Вторая строка нижней трети (роль, титул) — мельче имени.
SUBTITLE_SCALE = 0.62

ZONES = (
    "top-left", "top-center", "top-right",
    "middle-left", "center", "middle-right",
    "bottom-left", "bottom-center", "bottom-right",
)
DEFAULT_ZONE = "top-left"
DEFAULT_LOWER_THIRD_ZONE = "bottom-left"

CORNER = "corner"
LOWER_THIRD = "lower_third"


@dataclass(frozen=True, slots=True)
class Preset:
    """Каталожный стиль надписи.

    `box_color` — цвет подложки вместе с прозрачностью в записи ffmpeg
    (`black@0.6`). `border` — обводка глифов; она нужна там, где подложки нет,
    иначе белый текст пропадает на светлом кадре.
    """

    font_size: int
    color: str
    box: bool = False
    box_color: str = "black@0.6"
    border: int = 0


PRESETS: dict[str, Preset] = {
    "Минимал белый": Preset(font_size=64, color="white", border=6),
    "Плашка тёмная": Preset(font_size=60, color="white", box=True, box_color="black@0.62"),
    "Крупный жёлтый акцент": Preset(
        font_size=88, color="0xFACC15", box=True, box_color="black@0.45", border=2
    ),
    "Нижняя треть деловая": Preset(
        font_size=58, color="white", box=True, box_color="0x1E3A8A@0.85"
    ),
    "Плашка светлая": Preset(
        font_size=60, color="0x111827", box=True, box_color="white@0.86"
    ),
    "Контур крупный": Preset(font_size=96, color="white", border=9),
}
DEFAULT_PRESET = "Минимал белый"


@dataclass(slots=True)
class TextOverlay:
    """Одна надпись: что показать, где, когда и каким стилем."""

    text: str
    zone: str = DEFAULT_ZONE
    start: float = 0.0
    end: float = 0.0
    preset: str = DEFAULT_PRESET
    kind: str = CORNER
    # Вторая строка нижней трети: роль, титул. Для угловой плашки не нужна.
    subtitle: str = ""
    fade_in: bool = False
    fade_out: bool = False
    # Переопределения поверх пресета — оба необязательны.
    color: str | None = None
    font_size: int | None = None
    safe_zone: bool = False

    def style(self) -> Preset:
        base = PRESETS.get(self.preset, PRESETS[DEFAULT_PRESET])
        if self.color is None and self.font_size is None:
            return base
        return Preset(
            font_size=self.font_size or base.font_size,
            color=self.color or base.color,
            box=base.box,
            box_color=base.box_color,
            border=base.border,
        )


def field_value(raw: dict, *names, default=None):
    """Значение по первому имени, которое есть в словаре.

    Фронтенд шлёт camelCase, ТЗ и шаблоны написаны в snake_case — принимаем
    оба написания, как это уже делает `overlays_from_scenes`.
    """
    for name in names:
        if name in raw and raw[name] is not None:
            return raw[name]
    return default


def from_structure(structure: dict | None) -> list[TextOverlay]:
    """`structure_json["overlays"]` → список надписей.

    Пустой список и отсутствие ключа — одно и то же: базовый маршрут в этом
    случае работает ровно как до появления оверлеев.
    """
    raw_list = (structure or {}).get("overlays") or []
    overlays: list[TextOverlay] = []

    for raw in raw_list:
        if not isinstance(raw, dict):
            continue
        text = str(field_value(raw, "text", default="") or "").strip()
        if not text:
            continue

        kind = str(field_value(raw, "type", "kind", default=CORNER) or CORNER)
        # Берём только свои виды. Раньше проверки не было: у картинки этапа 2
        # нет поля `text`, и она отсеивалась сама. У бегущей строки текст есть,
        # и без этой строки она рисовалась дважды — один раз лентой, второй
        # неподвижной плашкой поверх неё.
        if kind not in (CORNER, LOWER_THIRD):
            continue
        default_zone = DEFAULT_LOWER_THIRD_ZONE if kind == LOWER_THIRD else DEFAULT_ZONE
        zone = str(field_value(raw, "zone", default=default_zone) or default_zone)
        if zone not in ZONES:
            zone = default_zone

        font_size = field_value(raw, "fontSize", "font_size")
        overlays.append(
            TextOverlay(
                text=text,
                zone=zone,
                start=float(field_value(raw, "startSec", "start_sec", default=0) or 0),
                end=float(field_value(raw, "endSec", "end_sec", default=0) or 0),
                preset=str(field_value(raw, "stylePreset", "style_preset", default=DEFAULT_PRESET)),
                kind=kind,
                subtitle=str(field_value(raw, "subtitle", default="") or "").strip(),
                fade_in=bool(field_value(raw, "fadeIn", "fade_in", default=False)),
                fade_out=bool(field_value(raw, "fadeOut", "fade_out", default=False)),
                color=field_value(raw, "color"),
                font_size=int(font_size) if font_size else None,
                safe_zone=bool(field_value(raw, "safeZone", "safe_zone", default=False)),
            )
        )
    return overlays


def _columns(zone: str) -> str:
    """Горизонтальная координата зоны.

    `text_w` подставляет ffmpeg на рендере — ширину текста заранее не узнать.
    """
    if zone.endswith("-left"):
        return str(MARGIN_X)
    if zone.endswith("-right"):
        return f"w-text_w-{MARGIN_X}"
    return "(w-text_w)/2"


def _row_top(zone: str, block_height: float) -> str:
    """Вертикальная координата верха блока с учётом безопасных полей."""
    if zone.startswith("top-"):
        return f"{MARGIN_TOP}"
    if zone.startswith("bottom-"):
        return f"h-{MARGIN_BOTTOM}-{block_height:.0f}"
    return f"(h-{block_height:.0f})/2"


def _alpha(overlay: TextOverlay) -> str | None:
    """Прозрачность для fade_in/fade_out.

    Запятые внутри выражения экранируются — в значении опции фильтра они
    иначе читаются как начало следующего фильтра. Та же запись, что в
    `overlays._fade_alpha`.
    """
    ramps: list[str] = []
    if overlay.fade_in:
        ramps.append(f"max((t-{overlay.start:.3f})/{FADE_SEC}\\,0)")
    if overlay.fade_out:
        ramps.append(f"max(({overlay.end:.3f}-t)/{FADE_SEC}\\,0)")
    if not ramps:
        return None
    inner = ramps[0] if len(ramps) == 1 else f"min({ramps[0]}\\,{ramps[1]})"
    return f"min(1\\,{inner})"


def _write_text(workdir: Path, name: str, text: str) -> str:
    path = workdir / f"{name}.txt"
    path.write_text(text, encoding="utf-8", newline="\n")
    return escape_path(path)


def _drawtext(
    *,
    font: str | None,
    textfile: str,
    style: Preset,
    size: float,
    x_expr: str,
    y_expr: str,
    enable: str,
    alpha: str | None,
    line_spacing: int = 0,
) -> str:
    parts = [
        f"textfile='{textfile}'",
        f"fontcolor={style.color}",
        # Без этого drawtext прогоняет текст через своё раскрытие, и одинокий
        # «%» («Скидка 20%») глотает надпись целиком: ffmpeg возвращает 0, а в
        # кадре пусто. Переменные {{var}} подставляет templating до ffmpeg,
        # поэтому раскрытие нам не нужно вовсе.
        "expansion=none",
        f"fontsize={size:.0f}",
        f"x={x_expr}",
        f"y={y_expr}",
        f"enable='{enable}'",
    ]
    if font:
        parts.insert(0, f"fontfile='{escape_path(font)}'")
    if style.box:
        # Отступ подложки от глифов — доля кегля, иначе на крупном тексте
        # плашка сидит впритык, а на мелком выглядит раздутой.
        parts.append("box=1")
        parts.append(f"boxcolor={style.box_color}")
        parts.append(f"boxborderw={round(size * 0.35)}")
    if style.border:
        parts.append(f"borderw={style.border}")
        parts.append("bordercolor=black@0.85")
    if line_spacing:
        parts.append(f"line_spacing={line_spacing}")
    if alpha:
        parts.append(f"alpha='{alpha}'")
    return "drawtext=" + ":".join(parts)


def build_text_filters(
    overlays: list[TextOverlay], workdir: Path, duration: float = 0.0
) -> list[str]:
    """Надписи → цепочка `drawtext`.

    `duration` — длина ролика: окно показа за концом видео обрезается по ней,
    иначе фильтр остаётся с окном, до которого дело не доходит, а надпись с
    `end` за пределами ролика молча пропадает вместе с fade-out.

    Файлы с текстом кладутся в `workdir` — их удаляет вызывающий код вместе с
    остальными промежуточными файлами.
    """
    font = find_font()
    workdir.mkdir(parents=True, exist_ok=True)
    filters: list[str] = []

    for index, overlay in enumerate(overlays):
        start = max(overlay.start, 0.0)
        end = overlay.end
        if duration:
            end = min(end, duration)
        if end <= start:
            continue

        clamped = TextOverlay(
            text=overlay.text, zone=overlay.zone, start=start, end=end,
            preset=overlay.preset, kind=overlay.kind, subtitle=overlay.subtitle,
            fade_in=overlay.fade_in, fade_out=overlay.fade_out,
            color=overlay.color, font_size=overlay.font_size, safe_zone=overlay.safe_zone,
        )
        if overlay.kind == LOWER_THIRD:
            filters.extend(_lower_third(clamped, font, workdir, index))
        else:
            filters.extend(_corner(clamped, font, workdir, index))

    return filters


def _fit_safe_text(text: str, font: str | None, style: Preset) -> tuple[list[str], int]:
    """Wrap using the render font's glyph widths, keeping every word visible."""
    from PIL import ImageFont
    for size in range(style.font_size, max(28, round(style.font_size*.6))-1, -2):
        padding = max(style.border, round(size*.35) if style.box else 0) + 4
        width = IG_WIDTH - 2*MARGIN_X - 2*padding
        face = ImageFont.truetype(font, size) if font else None
        measure = face.getlength if face else lambda value: len(value)*size*.8
        lines = []
        for paragraph in text.splitlines():
            current = ""
            for word in paragraph.split():
                candidate = (current+" "+word).strip()
                if measure(candidate) <= width:
                    current = candidate
                    continue
                if current: lines.append(current)
                current = ""
                for char in word:
                    if current and measure(current+char) > width:
                        lines.append(current);current = ""
                    current += char
            if current: lines.append(current)
        if len(lines) <= 5:
            return lines, size
    raise ValueError("Сократите заголовок: текст не помещается в безопасную область")


def _corner(overlay: TextOverlay, font: str | None, workdir: Path, index: int) -> list[str]:
    """Угловая плашка: весь текст одним `drawtext`, подложка общая на блок."""
    style = overlay.style()
    lines = [line for line in overlay.text.splitlines() if line.strip()]
    if overlay.safe_zone:
        lines, size = _fit_safe_text(overlay.text, font, style)
        style = replace(style, font_size=size)
    if not lines:
        return []

    block_height = len(lines) * style.font_size * LINE_HEIGHT
    textfile = _write_text(workdir, f"tov{index}", "\n".join(lines))

    return [
        _drawtext(
            font=font,
            textfile=textfile,
            style=style,
            size=style.font_size,
            x_expr=_columns(overlay.zone),
            y_expr=_row_top(overlay.zone, block_height),
            enable=f"between(t,{overlay.start:.3f},{overlay.end:.3f})",
            alpha=_alpha(overlay),
            line_spacing=round(style.font_size * (LINE_HEIGHT - 1)),
        )
    ]


def _lower_third(overlay: TextOverlay, font: str | None, workdir: Path, index: int) -> list[str]:
    """Нижняя треть: имя и под ним роль, мельче.

    Двумя `drawtext`, а не одним многострочным: у строк разный кегль, а
    `drawtext` рисует весь блок одним размером. Подложки стыкуются вплотную —
    вторая начинается там, где кончается первая, поэтому читаются как одна
    плашка.

    Строка всегда прижата к низу независимо от строки зоны: подпись спикера
    в середине кадра — это уже не нижняя треть. Колонку зоны учитываем.
    """
    style = overlay.style()
    name_size = style.font_size
    role_size = round(name_size * SUBTITLE_SCALE)

    name_height = name_size * LINE_HEIGHT
    role_height = role_size * LINE_HEIGHT if overlay.subtitle else 0
    block_height = name_height + role_height

    x_expr = _columns(overlay.zone)
    top = f"h-{MARGIN_BOTTOM}-{block_height:.0f}"
    window = f"between(t,{overlay.start:.3f},{overlay.end:.3f})"
    alpha = _alpha(overlay)

    filters = [
        _drawtext(
            font=font,
            textfile=_write_text(workdir, f"tov{index}_name", overlay.text),
            style=style,
            size=name_size,
            x_expr=x_expr,
            y_expr=top,
            enable=window,
            alpha=alpha,
        )
    ]

    if overlay.subtitle:
        filters.append(
            _drawtext(
                font=font,
                textfile=_write_text(workdir, f"tov{index}_role", overlay.subtitle),
                style=style,
                size=role_size,
                x_expr=x_expr,
                y_expr=f"{top}+{name_height:.0f}",
                enable=window,
                alpha=alpha,
            )
        )
    return filters
