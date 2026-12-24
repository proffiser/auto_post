"""Оверлеи, меняющиеся во времени: бегущая строка и прогресс-бар (этап 3).

Что отличает их от соседей. `text_overlays` и `image_overlays` рисуют
неподвижное: у надписи фиксированы координаты, у картинки — координаты и
размер, а время управляет только окном показа через `enable`. Здесь время
входит в саму геометрию: у строки от `t` зависит `x`, у бара — ширина
заполненной части. Отсюда два ограничения ffmpeg, вокруг которых построен
весь модуль.

**`drawbox` не умеет время.** В его выражениях `t` — это толщина рамки
(`thickness`), переменной времени нет вовсе. Бар, написанный как
`drawbox=w='iw*t/D'`, собирается, отрабатывает с кодом 0 и заливается на все
100% в каждом кадре. Поэтому заполнение бара рисуется `overlay`: полоса во всю
ширину кадра въезжает слева, `x = W*t/D - W`. Дорожка (незаполненная часть)
остаётся `drawbox` — ей анимация не нужна.

**`drawtext` не знает своей ширины заранее, а нам она нужна.** Бесшовный цикл
строки — это лента из нескольких копий текста с шагом `L = ширина + зазор`,
которая едет по `x = -mod(t*v, L)`. И `L`, и число копий надо знать при сборке
фильтра, а `text_w` ffmpeg считает только на рендере. Поэтому ширина меряется
заранее отдельным вызовом: текст рисуется на широком холсте, кадр жмётся в
одну строку пикселей, и в ней ищется последний непустой байт. Восемь тысяч
байт на разбор, без новых зависимостей.

Оба подготовительных вызова видео не трогают и проходом кодирования не
являются — граф по-прежнему собирается в один проход, как в этапах 0-2.
"""

import math
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from app.services import ffmpeg as ff
from app.services.ffmpeg import IG_HEIGHT, IG_WIDTH, escape_path
from app.services.text_overlays import (
    MARGIN_BOTTOM,
    MARGIN_TOP,
    ZONES,
    field_value,
)
from app.services.overlays import find_font

MODULE = "video_processing"

TICKER = "ticker"
PROGRESS = "progress"

# --- бегущая строка ---------------------------------------------------------

# Промо-строку привычнее видеть внизу, поэтому зона по умолчанию нижняя.
# Колонка зоны не действует: строка всегда во всю ширину, двигать её по
# горизонтали некуда — то же решение, что у `full_width` баннера этапа 2.
DEFAULT_TICKER_ZONE = "bottom-center"
# 120 px/s — средняя строка пересекает кадр за 1080/120 = 9 секунд: читается
# без спешки и не мельтешит.
DEFAULT_SPEED_PX = 120.0
MIN_SPEED_PX = 10.0
MAX_SPEED_PX = 2000.0
# Зазор между повторами как доля кегля: на глаз это примерно три пробела,
# достаточно, чтобы конец не читался слитно с началом.
GAP_SCALE = 3.0
# Холст для замера. Строка длиннее восьми тысяч пикселей — это уже не бегущая
# строка, а роман; замер такую обрежет, и это видно в логе.
MEASURE_CANVAS = 8000
LINE_HEIGHT = 1.6

# --- прогресс-бар -----------------------------------------------------------

# Верх кадра: там полосу ждут по привычке, и она не спорит с подписью
# Instagram, которая живёт внизу.
DEFAULT_BAR_POSITION = "top"
BAR_POSITIONS = ("top", "bottom")


@dataclass(frozen=True, slots=True)
class TickerPreset:
    """Оформление бегущей строки.

    `band` — подложка под строкой во всю ширину кадра. Без неё светлый кадр
    съедает белый текст, поэтому вариант без подложки идёт с обводкой глифов.
    """

    font_size: int
    color: str
    band: bool = True
    band_color: str = "black@0.6"
    border: int = 0


TICKER_PRESETS: dict[str, TickerPreset] = {
    "Тёмная полоса": TickerPreset(font_size=48, color="white", band_color="black@0.62"),
    "Без подложки": TickerPreset(font_size=48, color="white", band=False, border=5),
    "Акцентная": TickerPreset(font_size=48, color="0x111827", band_color="0xFACC15@0.92"),
}
DEFAULT_TICKER_PRESET = "Тёмная полоса"


@dataclass(frozen=True, slots=True)
class BarPreset:
    """Оформление прогресс-бара.

    `track_color` пустой — дорожки нет вовсе, видно только заполнение
    («Контур»).
    """

    height: int
    color: str
    track_color: str = "white@0.25"


BAR_PRESETS: dict[str, BarPreset] = {
    "Минимал": BarPreset(height=8, color="white", track_color="white@0.25"),
    "Акцент": BarPreset(height=10, color="0xFACC15", track_color="black@0.35"),
    "Контур": BarPreset(height=8, color="white", track_color=""),
}
DEFAULT_BAR_PRESET = "Минимал"


@dataclass(slots=True)
class Ticker:
    """Бегущая строка: что крутится, где, как быстро и сколько раз."""

    text: str
    zone: str = DEFAULT_TICKER_ZONE
    start: float = 0.0
    end: float = 0.0
    speed_px: float = DEFAULT_SPEED_PX
    # Альтернатива скорости: «строка должна пройти не меньше N раз за окно».
    # Задан — скорость считается из него, `speed_px` не используется.
    min_repeats: float | None = None
    loop: bool = True
    preset: str = DEFAULT_TICKER_PRESET
    color: str | None = None
    font_size: int | None = None

    def style(self) -> TickerPreset:
        base = TICKER_PRESETS.get(self.preset, TICKER_PRESETS[DEFAULT_TICKER_PRESET])
        if self.color is None and self.font_size is None:
            return base
        return TickerPreset(
            font_size=self.font_size or base.font_size,
            color=self.color or base.color,
            band=base.band,
            band_color=base.band_color,
            border=base.border,
        )


@dataclass(slots=True)
class ProgressBar:
    """Полоса «сколько осталось до конца»."""

    start: float = 0.0
    end: float = 0.0
    position: str = DEFAULT_BAR_POSITION
    preset: str = DEFAULT_BAR_PRESET
    height: int | None = None
    color: str | None = None
    # Пустая строка — осознанное «без дорожки»; None — «как в пресете».
    track_color: str | None = None

    def style(self) -> BarPreset:
        base = BAR_PRESETS.get(self.preset, BAR_PRESETS[DEFAULT_BAR_PRESET])
        if self.height is None and self.color is None and self.track_color is None:
            return base
        return BarPreset(
            height=self.height or base.height,
            color=self.color or base.color,
            track_color=base.track_color if self.track_color is None else self.track_color,
        )


def _number(value, default: float) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def tickers_from_structure(structure: dict | None) -> list[Ticker]:
    """`structure_json["overlays"]` → бегущие строки."""
    result: list[Ticker] = []
    for raw in (structure or {}).get("overlays") or []:
        if not isinstance(raw, dict):
            continue
        if str(field_value(raw, "type", "kind", default="") or "") != TICKER:
            continue
        text = str(field_value(raw, "text", default="") or "").strip()
        if not text:
            continue

        zone = str(field_value(raw, "zone", default=DEFAULT_TICKER_ZONE) or DEFAULT_TICKER_ZONE)
        if zone not in ZONES:
            zone = DEFAULT_TICKER_ZONE

        repeats = field_value(raw, "minRepeats", "min_repeats")
        font_size = field_value(raw, "fontSize", "font_size")
        result.append(
            Ticker(
                # Переводы строк в бегущей строке не имеют смысла — она одна.
                text=" ".join(text.split()),
                zone=zone,
                start=_number(field_value(raw, "startSec", "start_sec"), 0.0),
                end=_number(field_value(raw, "endSec", "end_sec"), 0.0),
                speed_px=_clamp(
                    _number(field_value(raw, "speedPx", "speed_px"), DEFAULT_SPEED_PX),
                    MIN_SPEED_PX,
                    MAX_SPEED_PX,
                ),
                min_repeats=max(_number(repeats, 0.0), 0.0) or None,
                # Цикл — умолчание: промо-строку должен увидеть и тот, кто
                # включил ролик с середины.
                loop=bool(field_value(raw, "loop", default=True)),
                preset=str(
                    field_value(raw, "stylePreset", "style_preset", default=DEFAULT_TICKER_PRESET)
                ),
                color=field_value(raw, "color"),
                font_size=int(font_size) if font_size else None,
            )
        )
    return result


def bars_from_structure(structure: dict | None, duration: float = 0.0) -> list[ProgressBar]:
    """`structure_json["overlays"]` → прогресс-бары.

    Окно по умолчанию — весь ролик: смысл бара в том, «сколько осталось до
    конца», и на сегмент он нужен редко.
    """
    result: list[ProgressBar] = []
    for raw in (structure or {}).get("overlays") or []:
        if not isinstance(raw, dict):
            continue
        if str(field_value(raw, "type", "kind", default="") or "") != PROGRESS:
            continue

        position = str(field_value(raw, "position", default=DEFAULT_BAR_POSITION) or "")
        if position not in BAR_POSITIONS:
            position = DEFAULT_BAR_POSITION

        end = _number(field_value(raw, "endSec", "end_sec"), 0.0)
        height = field_value(raw, "height")
        result.append(
            ProgressBar(
                start=_number(field_value(raw, "startSec", "start_sec"), 0.0),
                end=end or duration,
                position=position,
                preset=str(
                    field_value(raw, "stylePreset", "style_preset", default=DEFAULT_BAR_PRESET)
                ),
                height=int(height) if height else None,
                color=field_value(raw, "color"),
                track_color=field_value(raw, "trackColor", "track_color"),
            )
        )
    return result


# --- бегущая строка: подготовка --------------------------------------------


@dataclass(slots=True)
class PreparedTicker:
    """Строка, готовая к наложению: лента нарисована, шаг и скорость известны."""

    ticker: Ticker
    strip: Path
    # Период ленты: ширина текста плюс зазор. По нему же считается `mod`.
    period: int
    speed: float
    band_top: int
    band_height: int
    text_width: int

    @property
    def repeat_sec(self) -> float:
        """Через сколько секунд строка повторится."""
        return self.period / self.speed


async def prepare_tickers(
    tickers: list[Ticker], workdir: Path, duration: float = 0.0
) -> list[PreparedTicker]:
    """Померить строки и нарисовать ленты.

    Два вызова ffmpeg на строку, оба над текстом и без кодирования видео.
    Ленты кладутся в `workdir` — их удаляет `process_base` вместе с остальными
    промежуточными файлами.
    """
    font = find_font()
    workdir.mkdir(parents=True, exist_ok=True)
    prepared: list[PreparedTicker] = []

    for index, ticker in enumerate(tickers):
        start = max(ticker.start, 0.0)
        end = min(ticker.end, duration) if duration else ticker.end
        if end <= start:
            continue

        clamped = Ticker(
            text=ticker.text, zone=ticker.zone, start=start, end=end,
            speed_px=ticker.speed_px, min_repeats=ticker.min_repeats, loop=ticker.loop,
            preset=ticker.preset, color=ticker.color, font_size=ticker.font_size,
        )
        prepared.append(await _prepare_one(clamped, font, workdir, index))
    return prepared


async def _prepare_one(
    ticker: Ticker, font: str | None, workdir: Path, index: int
) -> PreparedTicker:
    style = ticker.style()
    text_file = workdir / f"tick{index}.txt"
    text_file.write_text(ticker.text, encoding="utf-8")

    text_width = await _measure(text_file, font, style.font_size)
    gap = round(style.font_size * GAP_SCALE)
    period = text_width + gap
    window = max(ticker.end - ticker.start, 0.001)

    if ticker.loop and ticker.min_repeats:
        # «Пройти N раз за окно» — скорость подбирается, а не задаётся.
        speed = _clamp(period * ticker.min_repeats / window, MIN_SPEED_PX, MAX_SPEED_PX)
    else:
        speed = ticker.speed_px

    band_height = round(style.font_size * LINE_HEIGHT)
    band_top = _band_top(ticker.zone, band_height)

    # Копий ровно столько, чтобы лента перекрывала кадр при любом сдвиге:
    # сдвиг лежит в (-period, 0], значит правый край ленты не ближе
    # (K-1)*period — этого должно хватить на ширину кадра.
    copies = math.ceil(IG_WIDTH / period) + 1 if ticker.loop else 1
    strip = workdir / f"tick{index}.png"
    await _draw_strip(
        strip, text_file, font, style, period=period, copies=copies, height=band_height
    )

    if ticker.loop and period / speed > window:
        logger.bind(module=MODULE).warning(
            f"Бегущая строка: период повтора {period / speed:.1f}с длиннее окна показа "
            f"{window:.1f}с — зритель, включивший ролик с середины, начала строки не "
            f"увидит. Поднимите speed_px или задайте min_repeats"
        )

    return PreparedTicker(
        ticker=ticker, strip=strip, period=period, speed=speed,
        band_top=band_top, band_height=band_height, text_width=text_width,
    )


def _drawtext(font: str | None, text_file: Path, style: TickerPreset, x: str, y: str) -> str:
    """`drawtext` для ленты. Оформление то же, что у надписей этапа 1."""
    parts = [
        f"textfile='{escape_path(text_file)}'",
        f"fontcolor={style.color}",
        # См. `text_overlays._drawtext`: без этого «Скидка 20%» не рисуется.
        "expansion=none",
        f"fontsize={style.font_size}",
        f"x={x}",
        f"y={y}",
    ]
    if font:
        parts.insert(0, f"fontfile='{escape_path(font)}'")
    if style.border:
        parts.append(f"borderw={style.border}")
        parts.append("bordercolor=black@0.85")
    return "drawtext=" + ":".join(parts)


async def _measure(text_file: Path, font: str | None, font_size: int) -> int:
    """Ширина строки в пикселях.

    Рисуем текст белым на чёрном холсте и сжимаем кадр до одной строки
    пикселей (`scale=...:1:flags=area` усредняет каждый столбец). Последний
    непустой байт и есть правый край текста. Разбирать приходится восемь тысяч
    байт — дешевле, чем тянуть в проект библиотеку метрик шрифта ради одного
    числа.
    """
    style = TickerPreset(font_size=font_size, color="white")
    raw = await ff.run_capture(
        [
            ff.ffmpeg_bin(),
            "-f", "lavfi", "-i", f"color=black:s={MEASURE_CANVAS}x{font_size * 2}",
            "-vf",
            f"{_drawtext(font, text_file, style, '0', '0')},"
            f"scale={MEASURE_CANVAS}:1:flags=area",
            "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-",
        ],
        timeout=120,
        what="замер ширины строки",
    )

    last = max((i for i, value in enumerate(raw) if value), default=-1)
    if last < 0:
        # Пустой замер означает, что drawtext ничего не нарисовал: нет шрифта
        # или текст из одних пробелов. Ширина в один пиксель не роняет сборку,
        # а строка просто не будет видна.
        logger.bind(module=MODULE).warning(
            f"Бегущая строка: не удалось померить ширину текста из {text_file.name} — "
            f"шрифт не найден или строка пуста"
        )
        return 1
    if last >= MEASURE_CANVAS - 1:
        logger.bind(module=MODULE).warning(
            f"Бегущая строка: текст шире холста замера ({MEASURE_CANVAS}px) — "
            f"строка будет обрезана, сократите текст или кегль"
        )
    return last + 1


async def _draw_strip(
    strip: Path,
    text_file: Path,
    font: str | None,
    style: TickerPreset,
    *,
    period: int,
    copies: int,
    height: int,
) -> None:
    """Лента: текст, повторённый `copies` раз с шагом `period`, на прозрачном фоне.

    Прозрачный, а не с залитой подложкой: подложка рисуется отдельно
    `drawbox` во всю ширину кадра и стоит на месте, пока лента едет.
    """
    width = period * copies
    chain = ",".join(
        _drawtext(font, text_file, style, str(offset * period), "(h-text_h)/2")
        for offset in range(copies)
    )
    await ff.run(
        [
            ff.ffmpeg_bin(),
            "-f", "lavfi", "-i", f"color=black@0.0:s={width}x{height},format=rgba",
            "-vf", chain,
            "-frames:v", "1",
            "-y", str(strip),
        ],
        timeout=120,
        what="лента бегущей строки",
    )


def _band_top(zone: str, band_height: int) -> int:
    """Вертикаль полосы с теми же безопасными полями, что у надписей."""
    if zone.startswith("top-"):
        return MARGIN_TOP
    if zone.startswith("bottom-"):
        return IG_HEIGHT - MARGIN_BOTTOM - band_height
    return round((IG_HEIGHT - band_height) / 2)


# --- сборка графа -----------------------------------------------------------


def build_ticker_graph(
    prepared: list[PreparedTicker], *, base_label: str, first_input: int
) -> tuple[list[str], list[str], str]:
    """Строки → входы ffmpeg и части `filter_complex`.

    Возвращает `(аргументы -i, части графа, метка результата)`; метка равна
    `base_label`, если крутить нечего.

    В цикле лента ездит по `x = -mod((t-start)*speed, period)`: сдвиг всегда
    лежит в `(-period, 0]`, а ширины ленты хватает, чтобы кадр был закрыт при
    любом сдвиге — отсюда бесшовность. Без цикла копия одна и просто едет
    справа налево: `x = W - (t-start)*speed`.
    """
    inputs: list[str] = []
    parts: list[str] = []
    label = base_label

    for offset, item in enumerate(prepared):
        index = first_input + offset
        ticker = item.ticker
        style = ticker.style()
        window = f"between(t,{ticker.start:.3f},{ticker.end:.3f})"

        if style.band:
            band = f"band{offset}"
            parts.append(
                f"[{label}]drawbox=x=0:y={item.band_top}:w=iw:h={item.band_height}:"
                f"color={style.band_color}:t=fill:enable='{window}'[{band}]"
            )
            label = band

        inputs += ["-i", str(item.strip)]
        if ticker.loop:
            # Запятая внутри значения опции экранируется — иначе она читается
            # как начало следующего фильтра.
            x_expr = f"-mod((t-{ticker.start:.3f})*{item.speed:.3f}\\,{item.period})"
        else:
            x_expr = f"{IG_WIDTH}-(t-{ticker.start:.3f})*{item.speed:.3f}"

        merged = f"tick{offset}"
        parts.append(
            f"[{label}][{index}:v]overlay=x='{x_expr}':y={item.band_top}:"
            f"enable='{window}'[{merged}]"
        )
        label = merged

    return inputs, parts, label


def build_bar_graph(
    bars: list[ProgressBar], *, base_label: str, first_input: int, duration: float
) -> tuple[list[str], list[str], str]:
    """Прогресс-бары → входы ffmpeg и части `filter_complex`.

    Дорожка — статичный `drawbox`, заполнение — полоса во всю ширину кадра,
    въезжающая слева: `x = W*(t-start)/(end-start) - W`. Через `drawbox`
    заполнение не сделать, см. шапку модуля.
    """
    inputs: list[str] = []
    parts: list[str] = []
    label = base_label
    # Счётчик входов ведём отдельно: у lavfi-источника четыре аргумента, и
    # выводить номер входа из длины списка — верный способ ошибиться.
    added = 0

    for offset, bar in enumerate(bars):
        start = max(bar.start, 0.0)
        end = min(bar.end, duration) if duration else bar.end
        if end <= start:
            continue

        style = bar.style()
        top = 0 if bar.position == "top" else IG_HEIGHT - style.height
        window = f"between(t,{start:.3f},{end:.3f})"

        if style.track_color:
            track = f"track{offset}"
            parts.append(
                f"[{label}]drawbox=x=0:y={top}:w=iw:h={style.height}:"
                f"color={style.track_color}:t=fill:enable='{window}'[{track}]"
            )
            label = track

        index = first_input + added
        added += 1
        inputs += [
            "-f", "lavfi",
            # Длительность у источника, а не через `-t`: незамкнутый вход
            # подвешивает рендер целиком — это уже проверено на картинках
            # этапа 2.
            "-i", f"color=c={style.color}:s={IG_WIDTH}x{style.height}:d={end:.3f},format=rgba",
        ]

        span = end - start
        merged = f"bar{offset}"
        parts.append(
            f"[{label}][{index}:v]overlay="
            f"x='{IG_WIDTH}*(t-{start:.3f})/{span:.3f}-{IG_WIDTH}':y={top}:"
            f"enable='{window}'[{merged}]"
        )
        label = merged

    return inputs, parts, label
