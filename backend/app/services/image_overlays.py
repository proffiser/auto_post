"""Картинки поверх кадра: логотип, водяной знак, баннер (этап 2 «Монтажа»).

Третий модуль оверлеев и, как и второй, отдельный не из любви к файлам.
`overlays.py` — надписи полного монтажа, привязанные к сценам. У
`text_overlays.py` семантика уже своя: независимое окно показа, девять зон,
пресеты. Здесь ломается ещё одно допущение обоих — что фильтр простой.
`drawtext` работает на одном потоке и живёт в `-vf`; `overlay` требует второй
вход, а значит `-filter_complex`, свои `-i` и разметку меток. Смешивать это с
разбором шрифтов и подложек значило бы переписать оба соседних модуля ради
третьего.

Зоны, поля и длительность появления берутся из `text_overlays` — картинка и
надпись в одной и той же зоне обязаны встать в одно и то же место, иначе
«снизу справа» означало бы разное для баннера и для подписи.

Позиция считается не в пикселях, а выражениями ffmpeg через `W`/`H` (кадр) и
`w`/`h` (картинка): высоту масштабированного изображения на момент сборки
фильтра мы не знаем, а ffmpeg её к этому времени уже посчитал. Заодно это
избавляет от ffprobe на каждый ассет.
"""

from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from app.services.ffmpeg import IG_HEIGHT, IG_WIDTH
from app.services.text_overlays import (
    FADE_SEC,
    MARGIN_BOTTOM,
    MARGIN_TOP,
    MARGIN_X,
    ZONES,
    field_value,
)

MODULE = "video_processing"

IMAGE = "image"

# Водяной знак обычно уводят в верхний угол, а верхний левый уже занят
# умолчанием текстовых плашек — на одинаковых дефолтах они бы слиплись.
DEFAULT_ZONE = "top-right"
DEFAULT_SIZE_PCT = 20.0
DEFAULT_OPACITY = 1.0

# Потолок масштаба. 200% ТЗ разрешает — картинка шире кадра обрежется краем,
# и это законный приём для баннера «в обрез». Но `scale` на десятки тысяч
# пикселей — это уже не оверлей, а способ занять память, поэтому предел есть.
MAX_SIZE_PCT = 1000.0
MIN_SIZE_PCT = 0.1

# За этим порогом апскейл начинает мылить: 400px, растянутые на 1000px, уже
# видно. Не запрет, а предупреждение в лог — что класть, решает пользователь.
UPSCALE_WARN_RATIO = 2.0


class MissingAsset(LookupError):
    """`asset_id` ни на что не указывает. Текст уходит пользователю в карточку."""


@dataclass(frozen=True, slots=True)
class Asset:
    """Готовый к наложению файл вместе с исходным размером.

    Размер нужен только ради предупреждения об апскейле, и он приходит из
    таблицы `overlay_assets`, а не из ffprobe: на рендере лишний запуск
    процесса на каждую картинку — это секунды на ровном месте.
    """

    path: Path
    width: int = 0
    height: int = 0


@dataclass(slots=True)
class ImageOverlay:
    """Одна картинка: что наложить, где, какого размера, когда и насколько видимо."""

    asset_id: str
    zone: str = DEFAULT_ZONE
    size_pct: float = DEFAULT_SIZE_PCT
    opacity: float = DEFAULT_OPACITY
    start: float = 0.0
    end: float = 0.0
    # Баннер во всю ширину кадра: зона тогда задаёт только строку (верх,
    # середина, низ), а колонка теряет смысл — растягивать некуда.
    full_width: bool = False
    fade_in: bool = False
    fade_out: bool = False
    x_pct: float | None = None
    y_pct: float | None = None
    width_pct: float | None = None
    height_pct: float | None = None

    @property
    def target_width(self) -> int:
        """Ширина картинки в кадре, пикселей."""
        if self.width_pct is not None:
            return max(1, round(IG_WIDTH * self.width_pct / 100))
        if self.full_width:
            return IG_WIDTH
        return max(1, round(IG_WIDTH * self.size_pct / 100))

    @property
    def target_height(self) -> int | None:
        return max(1, round(IG_HEIGHT * self.height_pct / 100)) if self.height_pct is not None else None

    @property
    def needs_loop(self) -> bool:
        """Нужен ли зацикленный вход.

        Картинка — один кадр, и `fade` на ней нечего анимировать: у входа
        единственная временная точка. Появление и угасание требуют потока,
        то есть `-loop 1`, а он бесконечен и без `-t` вешает рендер намертво.
        Ставим и то и другое, но только там, где fade действительно просили:
        без него дешевле отдать overlay один кадр и дать ему повторяться.
        """
        return self.fade_in or self.fade_out


def from_structure(structure: dict | None) -> list[ImageOverlay]:
    """`structure_json["overlays"]` → список картинок.

    Разбирается тот же ключ, что и у надписей, — по `type`. Записи с другим
    типом достаются `text_overlays.from_structure`, и наоборот: там запись без
    непустого `text` отсеивается сама, поэтому два разбора одного списка не
    пересекаются.
    """
    raw_list = (structure or {}).get("overlays") or []
    overlays: list[ImageOverlay] = []

    for raw in raw_list:
        if not isinstance(raw, dict):
            continue
        if str(field_value(raw, "type", "kind", default="") or "") != IMAGE:
            continue

        asset_id = str(field_value(raw, "assetId", "asset_id", default="") or "").strip()
        if not asset_id:
            continue

        zone = str(field_value(raw, "zone", default=DEFAULT_ZONE) or DEFAULT_ZONE)
        if zone not in ZONES:
            zone = DEFAULT_ZONE

        custom = _custom_rect(raw)
        overlays.append(
            ImageOverlay(
                asset_id=asset_id,
                zone=zone,
                size_pct=_clamp(
                    _number(field_value(raw, "sizePct", "size_pct"), DEFAULT_SIZE_PCT),
                    MIN_SIZE_PCT,
                    MAX_SIZE_PCT,
                ),
                # Прозрачность клампится, а не отвергается: 1.5 в поле — это
                # почти наверняка «непрозрачно», а не повод уронить монтаж.
                opacity=_clamp(
                    _number(field_value(raw, "opacity"), DEFAULT_OPACITY), 0.0, 1.0
                ),
                start=_number(field_value(raw, "startSec", "start_sec"), 0.0),
                end=_number(field_value(raw, "endSec", "end_sec"), 0.0),
                full_width=bool(field_value(raw, "fullWidth", "full_width", default=False)),
                fade_in=bool(field_value(raw, "fadeIn", "fade_in", default=False)),
                fade_out=bool(field_value(raw, "fadeOut", "fade_out", default=False)),
                x_pct=custom[0] if custom else None,
                y_pct=custom[1] if custom else None,
                width_pct=custom[2] if custom else None,
                height_pct=custom[3] if custom else None,
            )
        )
    return overlays


def _custom_rect(raw: dict) -> tuple[float, float, float, float] | None:
    """Координаты в процентах кадра; неполный прямоугольник не применяем."""
    import math

    values = [field_value(raw, camel, snake) for camel, snake in (
        ("xPct", "x_pct"), ("yPct", "y_pct"), ("widthPct", "width_pct"), ("heightPct", "height_pct"),
    )]
    try:
        x, y, width, height = (float(value) for value in values)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(value) for value in (x, y, width, height)):
        return None
    width = _clamp(width, 5, 100)
    height = _clamp(height, 2, 100)
    return (_clamp(x, 0, 100 - width), _clamp(y, 0, 100 - height), width, height)


def _number(value, default: float) -> float:
    """Число из структуры. Мусор в поле — берём умолчание, а не падаем."""
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def plan(
    overlays: list[ImageOverlay], assets: dict[str, Asset], duration: float = 0.0
) -> list[tuple[ImageOverlay, Asset]]:
    """Оставить те картинки, которые действительно попадут в кадр.

    Окно показа обрезается по длине ролика — так же, как у надписей
    (`build_text_filters`): `end_sec` за концом видео означает «до конца», а
    не «фильтр, до которого не дойдёт дело».

    Ненайденный `asset_id` — это ошибка, а не повод тихо пропустить картинку:
    пользователь ждёт логотип на ролике и должен узнать, что его нет, из
    карточки проекта, а не по отсутствию логотипа в опубликованном видео.
    """
    resolved: list[tuple[ImageOverlay, Asset]] = []

    for overlay in overlays:
        asset = assets.get(overlay.asset_id)
        if asset is None or not asset.path.exists():
            raise MissingAsset(f"Картинка-оверлей {overlay.asset_id} не найдена")

        start = max(overlay.start, 0.0)
        end = min(overlay.end, duration) if duration else overlay.end
        if end <= start:
            continue

        _warn_on_upscale(overlay, asset)
        resolved.append(
            (
                ImageOverlay(
                    asset_id=overlay.asset_id,
                    zone=overlay.zone,
                    size_pct=overlay.size_pct,
                    opacity=overlay.opacity,
                    start=start,
                    end=end,
                    full_width=overlay.full_width,
                    fade_in=overlay.fade_in,
                    fade_out=overlay.fade_out,
                    x_pct=overlay.x_pct,
                    y_pct=overlay.y_pct,
                    width_pct=overlay.width_pct,
                    height_pct=overlay.height_pct,
                ),
                asset,
            )
        )
    return resolved


def _warn_on_upscale(overlay: ImageOverlay, asset: Asset) -> None:
    if not asset.width:
        return
    ratio = overlay.target_width / asset.width
    if ratio > UPSCALE_WARN_RATIO:
        logger.bind(module=MODULE).warning(
            f"Оверлей {asset.path.name}: исходник {asset.width}px растягивается до "
            f"{overlay.target_width}px (×{ratio:.1f}) — картинка замылится, "
            f"нужен файл побольше"
        )


def build_graph(
    resolved: list[tuple[ImageOverlay, Asset]],
    *,
    base_label: str,
    first_input: int,
    duration: float,
) -> tuple[list[str], list[str], str]:
    """Картинки → входы ffmpeg и куски `filter_complex`.

    Возвращает `(аргументы -i, части графа, метка результата)`. Метка равна
    `base_label`, если накладывать нечего, — вызывающий код тогда просто
    работает дальше с прежним потоком.

    Каждая картинка проходит два фильтра. Сначала подготовка на своём входе:
    масштаб от ширины кадра, `rgba` (без него `colorchannelmixer` нечего
    менять у jpeg, а у png потерялась бы альфа), прозрачность и появление.
    Затем собственно `overlay` на текущий поток — со своим окном показа в
    `enable`, чтобы вне окна кадр шёл мимо фильтра нетронутым.

    Наложения идут цепочкой одно за другим: порядок в списке — порядок слоёв.
    """
    inputs: list[str] = []
    parts: list[str] = []
    label = base_label

    for offset, (overlay, asset) in enumerate(resolved):
        index = first_input + offset

        if overlay.needs_loop:
            # `-t` обязателен: без него зацикленный вход бесконечен, и ffmpeg
            # не завершает проход вовсе — проверено. Длину берём по ролику, но
            # не короче окна показа: если ffprobe не смог прочитать
            # длительность, ноль обрезал бы вход в пустоту.
            inputs += ["-loop", "1", "-t", f"{max(duration, overlay.end):.3f}"]
        inputs += ["-i", str(asset.path)]

        prepared = f"img{offset}"
        parts.append(f"[{index}:v]{','.join(_prepare(overlay))}[{prepared}]")

        merged = f"ovl{offset}"
        parts.append(
            f"[{label}][{prepared}]"
            f"overlay=x={_x_expr(overlay)}:y={_y_expr(overlay)}:"
            f"enable='between(t,{overlay.start:.3f},{overlay.end:.3f})'[{merged}]"
        )
        label = merged

    return inputs, parts, label


def _prepare(overlay: ImageOverlay) -> list[str]:
    """Фильтры на входе картинки: размер, прозрачность, появление."""
    # `-1` по высоте — пропорции исходника сохраняются, картинку не сплющивает.
    filters = [f"scale={overlay.target_width}:{overlay.target_height or -1}", "format=rgba"]

    if overlay.opacity < 1.0:
        # Умножает существующую альфу, а не заменяет её: прозрачный фон
        # логотипа остаётся прозрачным и на 50% непрозрачности.
        filters.append(f"colorchannelmixer=aa={overlay.opacity:.3f}")

    if overlay.fade_in:
        filters.append(
            f"fade=t=in:st={overlay.start:.3f}:d={FADE_SEC}:alpha=1"
        )
    if overlay.fade_out:
        filters.append(
            f"fade=t=out:st={max(overlay.end - FADE_SEC, 0):.3f}:d={FADE_SEC}:alpha=1"
        )
    return filters


def _x_expr(overlay: ImageOverlay) -> str:
    """Горизонталь. `W` — ширина кадра, `w` — ширина картинки (ffmpeg)."""
    if overlay.x_pct is not None:
        return str(round(IG_WIDTH * overlay.x_pct / 100))
    if overlay.full_width:
        # Баннер во всю ширину прижимается к краям: боковое поле здесь как раз
        # то, чего от него не ждут.
        return "0"
    if overlay.zone.endswith("-left"):
        return str(MARGIN_X)
    if overlay.zone.endswith("-right"):
        return f"W-w-{MARGIN_X}"
    return "(W-w)/2"


def _y_expr(overlay: ImageOverlay) -> str:
    """Вертикаль с теми же безопасными полями, что у надписей."""
    if overlay.y_pct is not None:
        return str(round(IG_HEIGHT * overlay.y_pct / 100))
    if overlay.zone.startswith("top-"):
        return str(MARGIN_TOP)
    if overlay.zone.startswith("bottom-"):
        return f"H-h-{MARGIN_BOTTOM}"
    return "(H-h)/2"
