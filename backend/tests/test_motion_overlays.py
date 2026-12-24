"""Движущиеся оверлеи базового маршрута (этап 3): бегущая строка и прогресс-бар.

Первые оверлеи, у которых от времени зависит геометрия, а не только окно
показа. Поэтому проверки здесь смотрят не на один кадр, а на серию: плавность
— это отсутствие скачка между соседними кадрами, бесшовность — отсутствие
кадра без текста, синхронность бара — совпадение ширины заполнения с долей
прошедшего времени.

Разбор кадра тот же, что в `test_image_overlays.py`: цвета выбраны так, чтобы
маска однозначно отделяла нужный слой от фона.

Нумерация проверок — из ТЗ этапа 3.
"""

import subprocess
from pathlib import Path

import numpy as np
import pytest

from app.services import ffmpeg as ff
from app.services import motion_overlays as mov
from app.services import text_overlays as tov
from app.services.composer import NOISE_FILTER, process_base
from app.services.ffmpeg import IG_HEIGHT, IG_WIDTH
from app.services.text_overlays import MARGIN_BOTTOM, MARGIN_TOP

pytestmark = [
    pytest.mark.real_ffmpeg,
    pytest.mark.skipif(not ff.ffmpeg_available(), reason="ffmpeg не установлен"),
]

DURATION = 10
BACKGROUND = (46, 52, 64)
# Тот самый текст из ТЗ: со знаком процента, на котором drawtext раньше молчал.
PROMO = "Скидка 20% по промокоду AUTUMN — только до конца недели"


def _make_source(path: Path, size: str = f"{IG_WIDTH}x{IG_HEIGHT}") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            ff.ffmpeg_bin(),
            "-f", "lavfi", "-i", f"color=c=0x2E3440:size={size}:rate=30:duration={DURATION}",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={DURATION}",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", "-y", str(path),
        ],
        capture_output=True, check=True, timeout=180,
    )
    return path


@pytest.fixture(scope="module")
def source(tmp_path_factory) -> Path:
    return _make_source(tmp_path_factory.mktemp("mov") / "source.mp4")


@pytest.fixture(scope="module")
def wide_source(tmp_path_factory) -> Path:
    return _make_source(tmp_path_factory.mktemp("mov-wide") / "wide.mp4", size="640x360")


# --- разбор кадра -----------------------------------------------------------


def rgb(video: Path, at: float) -> np.ndarray:
    raw = subprocess.run(
        [
            ff.ffmpeg_bin(), "-ss", f"{at}", "-i", str(video),
            "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "-",
        ],
        capture_output=True, check=True, timeout=120,
    ).stdout
    return np.frombuffer(raw, dtype=np.uint8).reshape(IG_HEIGHT, IG_WIDTH, 3)


def white(frame: np.ndarray) -> np.ndarray:
    """Маска белого: и текст строки, и заполнение бара пресета «Минимал»."""
    return (frame[:, :, 0] > 180) & (frame[:, :, 1] > 180) & (frame[:, :, 2] > 180)


def yellow(frame: np.ndarray) -> np.ndarray:
    """Маска жёлтого 0xFACC15 — заполнение бара пресета «Акцент»."""
    return (frame[:, :, 0] > 190) & (frame[:, :, 2] < 130)


def band_rows(prepared: mov.PreparedTicker) -> slice:
    """Строки кадра, занятые полосой бегущей строки, без самых краёв."""
    return slice(prepared.band_top + 10, prepared.band_top + prepared.band_height - 10)


def ink_columns(mask: np.ndarray) -> np.ndarray:
    """Номера столбцов, где что-то нарисовано."""
    return np.where(mask.any(axis=0))[0]


def band_series(
    video: Path, start: float, count: int, prepared: mov.PreparedTicker
) -> np.ndarray:
    """`count` подряд идущих кадров, свёрнутых в профили полосы.

    Профиль — сколько светлых точек в каждом столбце полосы. По краю чернил
    смещение ленты не померить: бесшовная строка закрывает кадр от края до
    края всегда, и `columns[0]`/`columns[-1]` стоят на 0 и 1079 постоянно.
    Двигается сам рисунок, поэтому и меряем рисунок.

    Кадры вынимаются одним вызовом ffmpeg, а не по одному с `-ss`: так они
    гарантированно идут подряд, без вопросов к точности перемотки.
    """
    top = prepared.band_top + 10
    # Высоту округляем до чётной: `crop` на yuv420p сам урезает нечётную,
    # и распаковка кадров разъезжается на строку.
    height = (prepared.band_height - 20) // 2 * 2
    raw = subprocess.run(
        [
            ff.ffmpeg_bin(), "-ss", f"{start}", "-i", str(video),
            "-frames:v", str(count),
            "-vf", f"crop={IG_WIDTH}:{height}:0:{top}",
            "-pix_fmt", "gray", "-f", "rawvideo", "-",
        ],
        capture_output=True, check=True, timeout=180,
    ).stdout
    frames = np.frombuffer(raw, dtype=np.uint8).reshape(-1, height, IG_WIDTH)
    assert len(frames) == count, f"получено {len(frames)} кадров из {count}"
    return (frames > 180).sum(axis=1).astype(np.float64)


def shift_px(before: np.ndarray, after: np.ndarray, max_shift: int) -> int:
    """На сколько пикселей влево уехал рисунок между двумя профилями.

    Обычная взаимная корреляция: ищем сдвиг `d`, при котором `after[x]`
    ложится на `before[x + d]`. Профили центрируем, а сумму делим на длину
    перекрытия — иначе максимум всегда сползал бы к нулевому сдвигу.
    """
    a = before - before.mean()
    b = after - after.mean()
    best, best_score = 0, -np.inf
    for delta in range(max_shift + 1):
        overlap = (a[delta:] * b[: len(b) - delta]) if delta else (a * b)
        score = float(overlap.sum()) / len(overlap)
        if score > best_score:
            best_score, best = score, delta
    return best


async def render(
    source: Path, structure: dict, tmp_path: Path, name: str = "out"
) -> Path:
    target = tmp_path / f"{name}.mp4"
    await process_base(
        source_path=source,
        target_path=target,
        workdir=tmp_path / f"work_{name}",
        structure=structure,
    )
    return target


def ticker(text: str = PROMO, **extra) -> dict:
    return {
        "type": "ticker", "text": text,
        "startSec": 0, "endSec": DURATION,
        **extra,
    }


def progress(**extra) -> dict:
    return {"type": "progress", **extra}


async def prepared_one(text: str, tmp_path: Path, **extra) -> mov.PreparedTicker:
    """Подготовить одну строку — так же, как это делает `process_base`."""
    tickers = mov.tickers_from_structure({"overlays": [ticker(text, **extra)]})
    ready = await mov.prepare_tickers(tickers, tmp_path / "prep", duration=DURATION)
    assert ready, "строка не подготовилась"
    return ready[0]


# --- П1: строка рисуется, кириллица и процент целы --------------------------


async def test_p1_ticker_is_drawn_with_cyrillic_and_percent(source, tmp_path):
    """П1. Строка доезжает до кадра целиком — вместе со знаком процента.

    Что буквы читаются, а не превратились в квадраты, проверено кадром
    глазами. Здесь закрепляется остальное: шрифт найден, текст доехал в utf-8,
    и `%` не съел надпись.
    """
    assert tov.find_font(), "шрифт не найден"

    before = rgb(source, 4)
    video = await render(source, {"overlays": [ticker()]}, tmp_path)
    after = rgb(video, 4)

    assert white(before).sum() == 0, "фон не должен содержать белых точек"
    assert white(after).sum() > 3000, "строка не нарисовалась"


async def test_p1_percent_no_longer_swallows_the_line(tmp_path):
    """П1б. Знак процента раньше глотал надпись целиком — теперь нет.

    `drawtext` по умолчанию прогоняет текст через своё раскрытие, и одинокий
    `%` ронял всю строку в пустоту с кодом возврата 0. Меряем ширину текста
    с процентом и без: с процентом она должна быть даже больше.
    """
    with_percent = await prepared_one("Скидка 20% сегодня", tmp_path / "a")
    without = await prepared_one("Скидка 20 сегодня", tmp_path / "b")

    assert with_percent.text_width > 100, "текст с процентом не нарисовался"
    assert with_percent.text_width > without.text_width, "знак процента потерялся"


async def test_p1_measurement_is_not_an_encoding_pass(source, tmp_path, monkeypatch):
    """П1в. Подготовка строки видео не трогает.

    Замер и лента — это вызовы ffmpeg над текстом; проходом кодирования
    считается только тот, где есть `-c:v`.
    """
    commands: list[list[str]] = []
    original = ff.run

    async def spy(cmd, timeout=300, what="ffmpeg"):
        commands.append(cmd)
        return await original(cmd, timeout=timeout, what=what)

    monkeypatch.setattr(ff, "run", spy)

    await render(source, {"overlays": [ticker()]}, tmp_path)

    encoding = [cmd for cmd in commands if "-c:v" in cmd]
    prep = [cmd for cmd in commands if "-c:v" not in cmd]
    assert len(encoding) == 1, f"проходов кодирования {len(encoding)}, а не один"
    assert prep, "лента строки должна рисоваться отдельным вызовом"
    for cmd in prep:
        assert str(source) not in cmd, "подготовительный вызов трогает видео"


# --- П2: цикл по умолчанию --------------------------------------------------


async def test_p2_loop_is_the_default(tmp_path):
    """П2. Без указания `loop` строка крутится по кругу.

    Признак цикла в графе — `mod` в выражении для `x`: сдвиг заворачивается по
    периоду ленты. Одиночный проход считает `x` линейно и `mod` не содержит.
    """
    item = await prepared_one(PROMO, tmp_path)
    assert item.ticker.loop is True

    _, parts, _ = mov.build_ticker_graph([item], base_label="0:v", first_input=1)
    overlay = next(p for p in parts if "overlay=" in p)
    assert "mod(" in overlay, "строка по умолчанию должна крутиться"


async def test_p2_loop_false_makes_a_single_pass(source, tmp_path):
    """П2б. `loop=false` — один проход: строка уезжает и больше не появляется.

    Скорость берём такую, чтобы проход заведомо уложился в первые секунды
    ролика, — тогда «больше не появляется» можно проверить кадром.
    """
    structure = {"overlays": [ticker(loop=False, speedPx=800)]}
    video = await render(source, structure, tmp_path, "single")

    assert white(rgb(video, 1)).sum() > 1000, "строка не появилась в начале"
    assert white(rgb(video, 9)).sum() == 0, "строка вернулась, хотя цикл выключен"


async def test_p2_loop_repeats_within_the_window(source, tmp_path):
    """П2в. В цикле строка возвращается: начало текста видно дважды.

    Считаем не пиксели, а сдвиг ленты: он обязан пройти через ноль больше
    одного раза за окно показа.
    """
    item = await prepared_one(PROMO, tmp_path, minRepeats=3)
    passes = DURATION / item.repeat_sec
    assert passes >= 3, f"за окно уложилось {passes:.1f} прохода вместо трёх"


# --- П3: бесшовность --------------------------------------------------------


async def test_p3_no_frame_without_text(source, tmp_path):
    """П3. Ни в один момент строка не пропадает из кадра.

    Хвост уходит влево, начало уже входит справа — это и есть seamless.
    Проходим по кадрам с мелким шагом через несколько точек склейки и следим
    за минимумом плотности текста в полосе.
    """
    item = await prepared_one(PROMO, tmp_path, minRepeats=3)
    structure = {"overlays": [ticker(minRepeats=3)]}
    video = await render(source, structure, tmp_path, "seamless")

    rows = band_rows(item)
    step = item.repeat_sec / 12
    density = []
    at = 0.2
    while at < DURATION - 0.2:
        density.append(int(white(rgb(video, at))[rows].sum()))
        at += step

    assert len(density) > 20, "мало кадров для суждения о бесшовности"
    assert min(density) > 500, (
        f"в кадре почти нет текста: минимум {min(density)} пикселей — "
        f"между повторами появляется пустота"
    )


async def test_p3_strip_is_wide_enough_to_cover_the_frame(tmp_path):
    """П3б. Лента шире кадра на целый период — иначе дыра неизбежна.

    Сдвиг ленты лежит в `(-period, 0]`, значит её правый край не ближе
    `(копий-1) * period`. Этого должно хватать на ширину кадра при любом
    сдвиге — вот это и проверяется, независимо от длины конкретного текста.
    """
    for text in ("Коротко", PROMO, PROMO * 2):
        item = await prepared_one(text, tmp_path / str(len(text)))
        info = await ff.probe(item.strip)
        copies = info.width // item.period
        assert (copies - 1) * item.period >= IG_WIDTH, (
            f"лента из {copies} копий по {item.period}px не закрывает кадр"
        )


# --- П4: плавность ----------------------------------------------------------


async def test_p4_movement_has_no_jump_at_the_splice(source, tmp_path):
    """П4. Шаг между соседними кадрами всегда один — рывка в точке повтора нет.

    Скорость подобрана так, что за 40 кадров лента проходит больше периода,
    то есть точка склейки заведомо попадает внутрь отрезка. Если бы в ней был
    разрыв, один из шагов выбился бы из общего ряда.
    """
    item = await prepared_one(PROMO, tmp_path, minRepeats=3)
    structure = {"overlays": [ticker(minRepeats=3)]}
    video = await render(source, structure, tmp_path, "smooth")

    fps = 30
    per_frame = item.speed / fps
    # Берём отрезок чуть длиннее полного периода — тогда точка склейки внутри
    # него заведомо есть, где бы она ни оказалась.
    frames = round(item.repeat_sec * fps) + 5
    assert 2.0 + frames / fps < DURATION, "отрезок не помещается в ролик"

    series = band_series(video, 2.0, frames, item)
    steps = [
        shift_px(series[i], series[i + 1], max_shift=int(per_frame * 3))
        for i in range(frames - 1)
    ]

    assert max(steps) - min(steps) <= 2, f"шаг гуляет: {steps}"
    for step in steps:
        assert abs(step - per_frame) <= 2, (
            f"шаг {step}px вместо ~{per_frame:.1f}px — движение рваное: {steps}"
        )


async def test_p4_shift_is_continuous_in_the_expression(tmp_path):
    """П4б. Выражение сдвига непрерывно по построению.

    `-mod((t-start)*speed, period)` пробегает `(-period, 0]` и в точке
    заворота меняется ровно на период — то есть на длину, через которую стоит
    следующая копия. Разрыва картинки поэтому не возникает: проверяем, что в
    выражении именно период ленты, а не что-то другое.
    """
    item = await prepared_one(PROMO, tmp_path)
    _, parts, _ = mov.build_ticker_graph([item], base_label="0:v", first_input=1)
    overlay = next(p for p in parts if "overlay=" in p)

    assert f"\\,{item.period})" in overlay, "в mod не период ленты"
    assert item.period == item.text_width + round(item.ticker.style().font_size * mov.GAP_SCALE)


# --- П5: скорость в пикселях в секунду --------------------------------------


async def test_p5_speed_matches_pixels_per_second(source, tmp_path):
    """П5. За секунду лента уезжает ровно на `speed_px` пикселей."""
    speed = 200
    item = await prepared_one(PROMO, tmp_path, speedPx=speed)
    structure = {"overlays": [ticker(speedPx=speed)]}
    video = await render(source, structure, tmp_path, "speed")

    # 31 кадр при 30 fps — это ровно секунда между первым и последним.
    series = band_series(video, 1.0, 31, item)
    moved = shift_px(series[0], series[-1], max_shift=speed * 2)

    assert abs(moved - speed) <= speed * 0.05, (
        f"за секунду лента прошла {moved}px вместо {speed}px"
    )


async def test_p5_speed_scales_proportionally(source, tmp_path):
    """П5б. Вдвое большая скорость — вдвое больший путь за то же время."""
    paths = []
    for speed in (100, 200):
        item = await prepared_one(PROMO, tmp_path / f"s{speed}", speedPx=speed)
        structure = {"overlays": [ticker(speedPx=speed)]}
        video = await render(source, structure, tmp_path, f"sp{speed}")
        series = band_series(video, 1.0, 31, item)
        paths.append(shift_px(series[0], series[-1], max_shift=500))

    assert paths[0] > 0, f"на малой скорости лента не сдвинулась: {paths}"
    assert abs(paths[1] - 2 * paths[0]) <= paths[0] * 0.1, f"пути {paths} не в отношении 1:2"


async def test_p5_min_repeats_picks_the_speed(tmp_path):
    """П5в. `min_repeats` подбирает скорость под окно показа.

    Это ответ на главный смысл цикла из ТЗ: зритель, включивший ролик с
    середины, должен успеть увидеть промо целиком.
    """
    item = await prepared_one(PROMO, tmp_path, minRepeats=2)

    assert item.speed == pytest.approx(item.period * 2 / DURATION, rel=0.01)
    assert DURATION / item.repeat_sec == pytest.approx(2, rel=0.01)


async def test_p5_slow_line_is_reported(tmp_path):
    """П5г. Если строка не успевает повториться, об этом пишется в лог.

    Молчаливо оставлять промо непрочитанным нельзя: при 120 px/s длинная
    строка на десятисекундном ролике не проходит целиком ни разу.
    """
    from loguru import logger

    messages: list[str] = []
    sink = logger.add(lambda m: messages.append(m), level="WARNING")
    try:
        item = await prepared_one(PROMO, tmp_path, speedPx=120)
    finally:
        logger.remove(sink)

    assert item.repeat_sec > DURATION, "для этой проверки строка должна быть медленной"
    assert any("не увидит" in m for m in messages), messages


# --- П6: позиция строки -----------------------------------------------------


@pytest.mark.parametrize(
    "zone,check",
    [
        ("top-center", lambda top, h: top == MARGIN_TOP),
        ("center", lambda top, h: abs(top - (IG_HEIGHT - h) // 2) <= 1),
        ("bottom-center", lambda top, h: top + h == IG_HEIGHT - MARGIN_BOTTOM),
    ],
)
async def test_p6_zone_sets_the_row(tmp_path, zone, check):
    """П6. Зона задаёт строку кадра, безопасные поля те же, что у надписей."""
    item = await prepared_one(PROMO, tmp_path / zone, zone=zone)
    assert check(item.band_top, item.band_height), (
        f"зона {zone}: полоса на {item.band_top}, высота {item.band_height}"
    )


async def test_p6_column_of_the_zone_is_ignored(tmp_path):
    """П6б. Колонка зоны не действует: строка всегда во всю ширину."""
    tops = [
        (await prepared_one(PROMO, tmp_path / zone, zone=zone)).band_top
        for zone in ("bottom-left", "bottom-center", "bottom-right")
    ]
    assert len(set(tops)) == 1, f"колонка зоны сдвинула полосу: {tops}"


async def test_p6_line_stays_inside_safe_margins(source, tmp_path):
    """П6в. Полоса не заходит под интерфейс площадки."""
    structure = {"overlays": [ticker()]}
    video = await render(source, structure, tmp_path, "margins")
    mask = white(rgb(video, 4))

    assert not mask[IG_HEIGHT - MARGIN_BOTTOM :].any(), "строка ушла под подпись Instagram"


# --- П7: синхронность прогресс-бара -----------------------------------------


async def test_p7_bar_fill_follows_the_clock(source, tmp_path):
    """П7. Ширина заполнения совпадает с долей прошедшего времени."""
    structure = {"overlays": [progress()]}
    video = await render(source, structure, tmp_path, "bar")

    for at, expected in ((0.05, 0.005), (2.5, 0.25), (5.0, 0.5), (7.5, 0.75), (9.9, 0.99)):
        row = white(rgb(video, at))[2]
        lit = np.where(row)[0]
        filled = (int(lit[-1]) + 1) if lit.size else 0
        assert abs(filled / IG_WIDTH - expected) <= 0.02, (
            f"t={at}с: заполнено {filled / IG_WIDTH:.1%}, ожидалось {expected:.1%}"
        )


async def test_p7_bar_is_empty_at_the_start_and_full_at_the_end(source, tmp_path):
    """П7б. На нуле бар пуст, к концу заполнен целиком."""
    structure = {"overlays": [progress(stylePreset="Контур")]}
    video = await render(source, structure, tmp_path, "bar_edges")

    first = np.where(white(rgb(video, 0.0))[2])[0]
    last = np.where(white(rgb(video, 9.95))[2])[0]

    assert first.size == 0, "на нулевой секунде бар уже заполнен"
    assert last.size and int(last[-1]) >= IG_WIDTH - 8, "к концу бар не дошёл до края"


async def test_p7_bar_growth_is_monotonic(source, tmp_path):
    """П7в. Заполнение только растёт — назад бар не отматывает."""
    structure = {"overlays": [progress()]}
    video = await render(source, structure, tmp_path, "bar_mono")

    widths = []
    for at in (0.5, 2.0, 3.5, 5.0, 6.5, 8.0, 9.5):
        lit = np.where(white(rgb(video, at))[2])[0]
        widths.append(int(lit[-1]) + 1 if lit.size else 0)

    assert widths == sorted(widths), f"бар не монотонен: {widths}"
    assert len(set(widths)) == len(widths), f"бар замирал: {widths}"


# --- П8: окно бара ----------------------------------------------------------


async def test_p8_bar_covers_the_whole_clip_by_default():
    """П8. Без указания окна бар растянут на весь ролик."""
    bars = mov.bars_from_structure({"overlays": [progress()]}, duration=DURATION)

    assert len(bars) == 1
    assert (bars[0].start, bars[0].end) == (0.0, DURATION)


async def test_p8_bar_window_is_an_option(source, tmp_path):
    """П8б. Заданное окно работает: до него бара нет, внутри он идёт от нуля."""
    structure = {"overlays": [progress(startSec=4, endSec=8)]}
    video = await render(source, structure, tmp_path, "bar_window")

    assert not white(rgb(video, 2))[2].any(), "бар появился раньше окна"
    assert not white(rgb(video, 9.5))[2].any(), "бар остался после окна"

    middle = np.where(white(rgb(video, 6))[2])[0]
    assert middle.size, "внутри окна бара нет"
    assert abs((int(middle[-1]) + 1) / IG_WIDTH - 0.5) <= 0.05, "внутри окна бар не с нуля"


async def test_p8_bar_window_beyond_the_clip_is_clamped():
    """П8в. Окно за концом ролика обрезается по длине."""
    bars = mov.bars_from_structure(
        {"overlays": [progress(startSec=2, endSec=999)]}, duration=DURATION
    )
    _, parts, _ = mov.build_bar_graph(
        bars, base_label="0:v", first_input=1, duration=DURATION
    )

    assert parts, "бар не собрался"
    assert f"between(t,2.000,{DURATION}.000)" in parts[0]


# --- П9: пресеты бара -------------------------------------------------------


async def test_p9_presets_differ(source, tmp_path):
    """П9. Три пресета дают три разных бара, и это видно в кадре."""
    seen = []
    for preset in ("Минимал", "Акцент", "Контур"):
        structure = {"overlays": [progress(stylePreset=preset)]}
        video = await render(source, structure, tmp_path, f"pr{preset}")
        frame = rgb(video, 5.0)
        style = mov.BAR_PRESETS[preset]
        filled = yellow(frame) if preset == "Акцент" else white(frame)
        lit = np.where(filled[style.height // 2])[0]
        seen.append((style.height, int(lit[-1]) + 1 if lit.size else 0))

    assert seen[0][0] == 8 and seen[1][0] == 10, f"высоты пресетов не разошлись: {seen}"
    for height, filled in seen:
        assert abs(filled / IG_WIDTH - 0.5) <= 0.03, f"заполнение {filled} при высоте {height}"


async def test_p9_track_is_drawn_only_when_the_preset_has_one(source, tmp_path):
    """П9б. «Контур» — заполнение без дорожки, «Минимал» — с дорожкой."""
    minimal = await render(source, {"overlays": [progress()]}, tmp_path, "track_yes")
    outline = await render(
        source, {"overlays": [progress(stylePreset="Контур")]}, tmp_path, "track_no"
    )

    # Смотрим правую часть полосы, куда заполнение ещё не дошло.
    right = slice(IG_WIDTH - 200, IG_WIDTH)
    with_track = rgb(minimal, 2.0)[2, right].mean(axis=0)
    without = rgb(outline, 2.0)[2, right].mean(axis=0)

    assert with_track.mean() > without.mean() + 8, (
        f"дорожка не видна: с дорожкой {with_track}, без {without}"
    )
    assert abs(without.mean() - sum(BACKGROUND) / 3) < 10, "у «Контура» осталась дорожка"


async def test_p9_overrides_beat_the_preset(source, tmp_path):
    """П9в. Высота, цвет и дорожка переопределяются поштучно."""
    structure = {
        "overlays": [
            progress(stylePreset="Минимал", height=40, color="0xFACC15", trackColor="")
        ]
    }
    video = await render(source, structure, tmp_path, "override")
    frame = rgb(video, 5.0)

    assert yellow(frame)[20].any(), "цвет заполнения не применился"
    assert not yellow(frame)[45].any(), "бар выше заданных 40px"
    right = frame[20, IG_WIDTH - 200 :].mean(axis=0)
    assert abs(right.mean() - sum(BACKGROUND) / 3) < 10, "дорожка не снялась"


async def test_p9_bar_position_top_and_bottom(source, tmp_path):
    """П9г. Верх и низ кадра — у самой кромки, без безопасного поля."""
    top = await render(source, {"overlays": [progress()]}, tmp_path, "pos_top")
    bottom = await render(
        source, {"overlays": [progress(position="bottom")]}, tmp_path, "pos_bottom"
    )

    assert white(rgb(top, 5.0))[0:8].any(), "верхнего бара нет у кромки"
    assert not white(rgb(top, 5.0))[20:].any(), "верхний бар вылез ниже своей высоты"
    assert white(rgb(bottom, 5.0))[IG_HEIGHT - 8 :].any(), "нижнего бара нет у кромки"
    assert not white(rgb(bottom, 5.0))[: IG_HEIGHT - 20].any(), "нижний бар не внизу"


# --- П10: качество и один проход -------------------------------------------


async def test_p10_one_encoding_pass_without_noise(source, tmp_path, monkeypatch):
    """П10. Строка и бар вместе — по-прежнему один проход кодирования."""
    commands: list[list[str]] = []
    original = ff.run

    async def spy(cmd, timeout=300, what="ffmpeg"):
        commands.append(cmd)
        return await original(cmd, timeout=timeout, what=what)

    monkeypatch.setattr(ff, "run", spy)

    structure = {"overlays": [ticker(minRepeats=2), progress()]}
    video = await render(source, structure, tmp_path, "quality")

    encoding = [cmd for cmd in commands if "-c:v" in cmd]
    assert len(encoding) == 1, f"проходов кодирования {len(encoding)}"
    joined = " ".join(encoding[0])
    assert NOISE_FILTER not in joined, "в базовый маршрут просочился микрошум"
    assert "noise=" not in joined
    assert f"scale={IG_WIDTH}:{IG_HEIGHT}" not in joined, "валидный файл нормализован зря"

    info = await ff.probe(video)
    assert (info.width, info.height) == (IG_WIDTH, IG_HEIGHT)
    assert info.video_codec == "h264"
    assert info.audio_codec == "aac"
    assert ff.validate_for_instagram(info) == []

    pix_fmt = subprocess.run(
        [
            ff.ffmpeg_bin("ffprobe"), "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=pix_fmt", "-of", "csv=p=0", str(video),
        ],
        capture_output=True, text=True, check=True, timeout=60,
    ).stdout.strip()
    assert pix_fmt == "yuv420p"

    head = video.read_bytes()
    assert head.find(b"moov") < head.find(b"mdat"), "moov не в начале файла"


async def test_p10_invalid_source_normalizes_in_the_same_pass(
    wide_source, tmp_path, monkeypatch
):
    """П10б. Кривой вход — тот же один проход вместе с нормализацией."""
    commands: list[list[str]] = []
    original = ff.run

    async def spy(cmd, timeout=300, what="ffmpeg"):
        commands.append(cmd)
        return await original(cmd, timeout=timeout, what=what)

    monkeypatch.setattr(ff, "run", spy)

    structure = {"overlays": [ticker(), progress()]}
    video = await render(wide_source, structure, tmp_path, "wide")

    encoding = [cmd for cmd in commands if "-c:v" in cmd]
    assert len(encoding) == 1
    assert f"scale={IG_WIDTH}:{IG_HEIGHT}" in " ".join(encoding[0])

    info = await ff.probe(video)
    assert (info.width, info.height) == (IG_WIDTH, IG_HEIGHT)


# --- П11: все четыре типа вместе -------------------------------------------


async def test_p11_all_four_overlay_types_in_one_list(source, tmp_path, monkeypatch):
    """П11. Плашка, картинка, строка и бар в одном списке — один проход."""
    from app.services.image_overlays import Asset

    logo = tmp_path / "logo.png"
    subprocess.run(
        [
            ff.ffmpeg_bin(), "-f", "lavfi", "-i", "color=c=black:s=300x300,format=rgba",
            "-vf", "geq=r='255':g='40':b='40':a='if(lt((X-150)*(X-150)+(Y-150)*(Y-150),100*100),255,0)'",
            "-frames:v", "1", "-y", str(logo),
        ],
        capture_output=True, check=True, timeout=120,
    )

    commands: list[list[str]] = []
    original = ff.run

    async def spy(cmd, timeout=300, what="ffmpeg"):
        commands.append(cmd)
        return await original(cmd, timeout=timeout, what=what)

    monkeypatch.setattr(ff, "run", spy)

    structure = {
        "overlays": [
            {"type": "image", "assetId": "logo", "zone": "top-right", "sizePct": 15,
             "startSec": 0, "endSec": DURATION},
            ticker(minRepeats=2),
            progress(stylePreset="Акцент"),
            {"type": "corner", "text": "Плашка 50%", "zone": "middle-left",
             "startSec": 0, "endSec": DURATION, "stylePreset": "Плашка тёмная",
             "fontSize": 44},
        ]
    }
    target = tmp_path / "all.mp4"
    await process_base(
        source_path=source, target_path=target, workdir=tmp_path / "work_all",
        structure=structure,
        assets={"logo": Asset(path=logo, width=300, height=300)},
    )

    encoding = [cmd for cmd in commands if "-c:v" in cmd]
    assert len(encoding) == 1, f"проходов кодирования {len(encoding)}"

    frame = rgb(target, 5.0)
    red = (frame[:, :, 0] > 150) & (frame[:, :, 1] < 120) & (frame[:, :, 2] < 120)
    assert red[:IG_HEIGHT // 3, 2 * IG_WIDTH // 3 :].any(), "логотипа нет"
    assert yellow(frame)[5].any(), "бара нет"
    assert white(frame)[IG_HEIGHT // 3 : 2 * IG_HEIGHT // 3, : IG_WIDTH // 2].any(), "плашки нет"
    assert white(frame)[IG_HEIGHT - MARGIN_BOTTOM - 60 : IG_HEIGHT - MARGIN_BOTTOM].any(), (
        "бегущей строки нет"
    )


async def test_p11_ticker_is_not_drawn_twice(tmp_path):
    """П11б. Бегущая строка не подхватывается разбором надписей.

    У неё есть поле `text`, и до явной проверки типа `text_overlays` рисовал
    её ещё и неподвижной плашкой поверх ленты.
    """
    structure = {"overlays": [ticker()]}

    assert tov.from_structure(structure) == []
    assert len(mov.tickers_from_structure(structure)) == 1


# --- П12: регрессия ---------------------------------------------------------


async def test_p12_base_without_overlays_is_untouched(source, tmp_path, monkeypatch):
    """П12. Этап 0 цел: без оверлеев ролик проходит байт в байт."""
    commands: list[list[str]] = []
    original = ff.run

    async def spy(cmd, timeout=300, what="ffmpeg"):
        commands.append(cmd)
        return await original(cmd, timeout=timeout, what=what)

    monkeypatch.setattr(ff, "run", spy)

    target = await render(source, {}, tmp_path, "untouched")

    assert commands == [], "появился вызов ffmpeg там, где его не было"
    assert target.read_bytes() == source.read_bytes()


async def test_p12_percent_now_renders_in_stage_one_overlays(source, tmp_path):
    """П12б. Починка `%` дошла и до надписей этапа 1.

    Раньше «Скидка 20%» в текстовой плашке рисовалась пустотой, молча. Сравним
    кадр с процентом и без: текста должно стать не меньше.
    """
    def plate(text: str) -> dict:
        return {
            "overlays": [
                {"type": "corner", "text": text, "zone": "center",
                 "startSec": 0, "endSec": DURATION, "stylePreset": "Минимал белый"}
            ]
        }

    with_percent = await render(source, plate("Скидка 20%"), tmp_path, "pct_yes")
    without = await render(source, plate("Скидка 20"), tmp_path, "pct_no")

    ink_with = int(white(rgb(with_percent, 5)).sum())
    ink_without = int(white(rgb(without, 5)).sum())

    assert ink_with > 1000, "надпись с процентом снова пустая"
    assert ink_with > ink_without, "знак процента не нарисовался"


async def test_p12_full_route_still_carries_its_noise(source, tmp_path, monkeypatch):
    """П12в. Полный монтаж не тронут: микрошум на месте, движения нет."""
    from app.services.composer import compose_video

    commands: list[list[str]] = []
    original = ff.run

    async def spy(cmd, timeout=300, what="ffmpeg"):
        commands.append(cmd)
        return await original(cmd, timeout=timeout, what=what)

    monkeypatch.setattr(ff, "run", spy)

    target = tmp_path / "full.mp4"
    await compose_video(
        source_path=source, structure={}, target_path=target,
        workdir=tmp_path / "work_full", variables={},
    )

    joined = " ".join(" ".join(cmd) for cmd in commands)
    assert NOISE_FILTER in joined, "полный маршрут потерял микрошум"
    assert "mod(" not in joined, "бегущая строка просочилась в полный монтаж"

    info = await ff.probe(target)
    assert ff.validate_for_instagram(info) == []


# --- П13: граничные случаи --------------------------------------------------


async def test_p13_blank_and_broken_entries_are_skipped(tmp_path):
    """П13а. Пустой текст, мусор в списке и битые числа переживаются."""
    tickers = mov.tickers_from_structure(
        {
            "overlays": [
                "не словарь",
                {"type": "ticker"},
                {"type": "ticker", "text": "   "},
                ticker(zone="нет-такой", speedPx="быстро"),
            ]
        }
    )

    assert len(tickers) == 1
    assert tickers[0].zone == mov.DEFAULT_TICKER_ZONE
    assert tickers[0].speed_px == mov.DEFAULT_SPEED_PX


async def test_p13_speed_out_of_range_is_clamped():
    """П13б. Нулевая, отрицательная и абсурдная скорость клампятся."""
    speeds = [
        t.speed_px
        for t in mov.tickers_from_structure(
            {"overlays": [ticker(speedPx=0), ticker(speedPx=-50), ticker(speedPx=99999)]}
        )
    ]
    assert speeds == [mov.MIN_SPEED_PX, mov.MIN_SPEED_PX, mov.MAX_SPEED_PX]


async def test_p13_window_beyond_the_clip_is_clamped(tmp_path):
    """П13в. Окно строки за концом ролика обрезается по длине."""
    tickers = mov.tickers_from_structure({"overlays": [ticker(startSec=2, endSec=999)]})
    ready = await mov.prepare_tickers(tickers, tmp_path / "clamp", duration=DURATION)

    assert len(ready) == 1
    assert ready[0].ticker.end == DURATION


async def test_p13_window_entirely_past_the_clip_is_dropped(tmp_path):
    """П13г. Строка, целиком выпавшая за ролик, не готовится и не рисуется."""
    tickers = mov.tickers_from_structure({"overlays": [ticker(startSec=50, endSec=60)]})
    assert await mov.prepare_tickers(tickers, tmp_path / "past", duration=DURATION) == []


async def test_p13_very_long_text_still_covers_the_frame(tmp_path):
    """П13д. Очень длинная строка не ломает ленту: копия одна, но кадр закрыт."""
    item = await prepared_one(PROMO * 4, tmp_path / "long")
    info = await ff.probe(item.strip)

    assert item.text_width > IG_WIDTH
    assert info.width >= IG_WIDTH + item.period, "лента уже кадра плюс период"


async def test_p13_text_wider_than_the_measuring_canvas_is_reported(tmp_path):
    """П13е. Текст шире холста замера обрезается, но об этом пишут в лог."""
    from loguru import logger

    messages: list[str] = []
    sink = logger.add(lambda m: messages.append(m), level="WARNING")
    try:
        await prepared_one("Очень длинная строка. " * 200, tmp_path / "huge")
    finally:
        logger.remove(sink)

    assert any("шире холста замера" in m for m in messages), messages


async def test_p13_absurd_bar_height_does_not_break_the_frame(source, tmp_path):
    """П13ж. Высота бара в пол-экрана рисуется и кадр не ломает."""
    structure = {"overlays": [progress(height=200)]}
    video = await render(source, structure, tmp_path, "tall")

    info = await ff.probe(video)
    assert (info.width, info.height) == (IG_WIDTH, IG_HEIGHT)
    assert white(rgb(video, 5.0))[199].any(), "высокий бар не нарисовался"


async def test_p13_zero_length_bar_window_is_dropped():
    """П13з. Окно нулевой длины бар не рисует и на ноль не делит."""
    bars = mov.bars_from_structure(
        {"overlays": [progress(startSec=5, endSec=5)]}, duration=DURATION
    )
    _, parts, label = mov.build_bar_graph(
        bars, base_label="0:v", first_input=1, duration=DURATION
    )

    assert parts == []
    assert label == "0:v"


async def test_p13_source_without_audio_still_renders(tmp_path_factory, tmp_path):
    """П13и. Немой ролик: `-map 0:a?` не роняет проход и со строкой."""
    silent = tmp_path_factory.mktemp("mov-silent") / "silent.mp4"
    subprocess.run(
        [
            ff.ffmpeg_bin(), "-f", "lavfi", "-i",
            f"color=c=0x2E3440:size={IG_WIDTH}x{IG_HEIGHT}:rate=30:duration={DURATION}",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-an", "-y", str(silent),
        ],
        capture_output=True, check=True, timeout=180,
    )

    video = await render(silent, {"overlays": [ticker(), progress()]}, tmp_path, "silent")

    info = await ff.probe(video)
    assert (info.width, info.height) == (IG_WIDTH, IG_HEIGHT)
    assert not info.has_audio
    assert white(rgb(video, 5.0)).any(), "оверлеев нет в кадре"


# --- разбор структуры -------------------------------------------------------


async def test_structure_accepts_both_spellings():
    """camelCase от фронтенда и snake_case из ТЗ читаются одинаково."""
    camel = mov.tickers_from_structure(
        {"overlays": [{"type": "ticker", "text": "А", "startSec": 1, "endSec": 4,
                       "speedPx": 200, "minRepeats": 2, "stylePreset": "Без подложки",
                       "fontSize": 40}]}
    )[0]
    snake = mov.tickers_from_structure(
        {"overlays": [{"type": "ticker", "text": "А", "start_sec": 1, "end_sec": 4,
                       "speed_px": 200, "min_repeats": 2, "style_preset": "Без подложки",
                       "font_size": 40}]}
    )[0]

    assert camel == snake


async def test_unknown_preset_falls_back():
    """Неизвестный пресет не роняет монтаж."""
    ticker_item = mov.tickers_from_structure(
        {"overlays": [ticker(stylePreset="Такого нет")]}
    )[0]
    bar = mov.bars_from_structure(
        {"overlays": [progress(stylePreset="И такого нет")]}, duration=DURATION
    )[0]

    assert ticker_item.style() == mov.TICKER_PRESETS[mov.DEFAULT_TICKER_PRESET]
    assert bar.style() == mov.BAR_PRESETS[mov.DEFAULT_BAR_PRESET]


async def test_ticker_preset_without_band_uses_a_border(tmp_path):
    """«Без подложки» рисует обводку глифов вместо полосы."""
    item = await prepared_one(PROMO, tmp_path, stylePreset="Без подложки")
    _, parts, _ = mov.build_ticker_graph([item], base_label="0:v", first_input=1)

    assert not any("drawbox" in p for p in parts), "подложка нарисовалась"
    assert item.ticker.style().border > 0
