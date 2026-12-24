"""Текстовые оверлеи базового маршрута (этап 1).

Проверки визуальные по сути, поэтому кадр разбирается по пикселям: ffmpeg
отдаёт его сырой серой картинкой, дальше numpy считает, где на тёмном фоне
появились светлые точки. Так «текст в правом верхнем углу» становится
утверждением, которое можно прогнать в CI, а не только посмотреть глазами.

Нумерация проверок — из ТЗ этапа 1.
"""

import subprocess
from pathlib import Path

import numpy as np
import pytest

from app.services import ffmpeg as ff
from app.services import text_overlays as tov
from app.services.composer import NOISE_FILTER, process_base
from app.services.ffmpeg import IG_HEIGHT, IG_WIDTH
from app.services.text_overlays import MARGIN_BOTTOM, MARGIN_TOP, MARGIN_X

pytestmark = [
    pytest.mark.real_ffmpeg,
    pytest.mark.skipif(not ff.ffmpeg_available(), reason="ffmpeg не установлен"),
]

DURATION = 8
# Порог «это нарисованный текст, а не фон»: фон роликов тёмный (0x2E3440),
# глифы белые.
INK = 180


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
        capture_output=True,
        check=True,
        timeout=180,
    )
    return path


@pytest.fixture(scope="module")
def source(tmp_path_factory) -> Path:
    """Ролик уже в формате Reels: тёмная заливка 1080×1920 со звуком."""
    return _make_source(tmp_path_factory.mktemp("tov") / "source.mp4")


@pytest.fixture(scope="module")
def wide_source(tmp_path_factory) -> Path:
    """Горизонтальный 16:9 — надписям должна предшествовать нормализация."""
    return _make_source(tmp_path_factory.mktemp("tov-wide") / "wide.mp4", size="640x360")


def gray(video: Path, at: float) -> np.ndarray:
    """Кадр в момент `at` как матрица яркости 1920×1080."""
    raw = subprocess.run(
        [
            ff.ffmpeg_bin(),
            "-ss", f"{at}", "-i", str(video),
            "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-",
        ],
        capture_output=True,
        check=True,
        timeout=120,
    ).stdout
    return np.frombuffer(raw, dtype=np.uint8).reshape(IG_HEIGHT, IG_WIDTH)


def ink(frame: np.ndarray) -> int:
    return int((frame > INK).sum())


def cell(frame: np.ndarray, row: int, col: int) -> np.ndarray:
    """Одна из девяти клеток кадра — по ним и проверяются зоны."""
    h, w = IG_HEIGHT // 3, IG_WIDTH // 3
    return frame[row * h : (row + 1) * h, col * w : (col + 1) * w]


async def render(source: Path, structure: dict, tmp_path: Path, name: str = "out") -> Path:
    target = tmp_path / f"{name}.mp4"
    await process_base(
        source_path=source,
        target_path=target,
        workdir=tmp_path / f"work_{name}",
        structure=structure,
    )
    return target


def corner(text: str, zone: str, **extra) -> dict:
    return {
        "text": text, "zone": zone,
        "startSec": 0, "endSec": DURATION,
        "stylePreset": "Плашка тёмная", "fontSize": 48,
        **extra,
    }


def test_long_creative_hook_is_drawn_inside_safe_margins(tmp_path):
    text = "Смена номинала на 2 цента — неплохой результат для первого бонуса!"
    overlays=tov.from_structure({'overlays':[corner(text,'top-center',safeZone=True,fontSize=64)]})
    filters=tov.build_text_filters(overlays,tmp_path,duration=1)
    raw=subprocess.run([ff.ffmpeg_bin(),'-v','error','-f','lavfi','-i',f'color=black:s={IG_WIDTH}x{IG_HEIGHT}',
        '-vf',','.join(filters),'-frames:v','1','-pix_fmt','gray','-f','rawvideo','pipe:1'],capture_output=True,check=True,timeout=30).stdout
    frame=np.frombuffer(raw,dtype=np.uint8).reshape(IG_HEIGHT,IG_WIDTH)
    ys,xs=np.nonzero(frame>INK)
    assert len(xs)>1000
    assert xs.min()>=MARGIN_X and xs.max()<IG_WIDTH-MARGIN_X
    assert ys.min()>=MARGIN_TOP and ys.max()<MARGIN_TOP+IG_HEIGHT*.28
    assert ys.max()-ys.min()>100  # a single clipped line must not pass
    rendered=(tmp_path/'tov0.txt').read_text(encoding='utf-8')
    assert rendered.replace('\n',' ')==text


def test_top_captions_leave_opening_hook_clear_then_return_to_top(tmp_path):
    from app.services.subtitles import build_creative_ass
    timings=[{'word':'caption','start':start+i*.3,'end':start+(i+1)*.3} for start in [0,4] for i in range(6)]
    path=build_creative_ass(timings,tmp_path/'meme.ass','MEME',hook_end=3)
    bounds=[]
    for at in [1,5]:
        vf=f"setpts=PTS+{at}/TB,subtitles='{ff.escape_path(path)}'"
        raw=subprocess.run([ff.ffmpeg_bin(),'-v','error','-f','lavfi','-i',f'color=black:s={IG_WIDTH}x{IG_HEIGHT}',
            '-vf',vf,'-frames:v','1','-pix_fmt','gray','-f','rawvideo','pipe:1'],capture_output=True,check=True,timeout=30).stdout
        frame=np.frombuffer(raw,dtype=np.uint8).reshape(IG_HEIGHT,IG_WIDTH)
        ys,_=np.nonzero(frame>INK);assert len(ys)>100
        bounds.append((ys.min(),ys.max()))
    assert bounds[0][0]>IG_HEIGHT*.65
    assert bounds[1][1]<IG_HEIGHT*.35


# --- П1: кириллица ----------------------------------------------------------


async def test_p1_cyrillic_is_drawn(source, tmp_path):
    """П1. Русский текст доходит до кадра, а не теряется по дороге.

    Что буквы именно читаются, а не квадраты-тофу, проверено кадром глазами:
    отличить `.notdef` от глифа по количеству пикселей нельзя. Здесь
    закрепляется остальное: шрифт найден, текст доехал до `drawtext` в utf-8
    и в кадре появились светлые точки там, где их не было.
    """
    assert tov.find_font(), "шрифт не найден — drawtext возьмёт свой без кириллицы"

    before = gray(source, 4)
    video = await render(source, {"overlays": [corner("Проверка Ёё", "center")]}, tmp_path)
    after = gray(video, 4)

    assert ink(before) == 0, "фон не должен содержать светлых точек"
    assert ink(after) > 500, "текст не нарисовался"


async def test_p1_text_reaches_ffmpeg_as_utf8(tmp_path):
    """П1б. Текст уезжает файлом в utf-8 — так кириллица не ломает цепочку."""
    overlays = tov.from_structure({"overlays": [corner("Проверка Ёё", "center")]})
    filters = tov.build_text_filters(overlays, tmp_path, duration=DURATION)

    assert len(filters) == 1
    assert "textfile=" in filters[0]
    # Именно файлом, а не `:text=` строкой в аргументе: там кириллица, кавычки
    # и проценты разваливают цепочку.
    assert ":text=" not in filters[0]

    written = list(tmp_path.glob("*.txt"))
    assert [p.read_text(encoding="utf-8") for p in written] == ["Проверка Ёё"]


# --- П2: девять зон ---------------------------------------------------------


async def test_p2_every_zone_gets_its_own_cell(source, tmp_path):
    """П2. Девять надписей — девять клеток кадра, каждая занята."""
    structure = {
        "overlays": [corner(f"Ёё {i}", zone) for i, zone in enumerate(tov.ZONES)]
    }
    frame = gray(await render(source, structure, tmp_path), 4)

    empty = [
        zone
        for zone, (row, col) in zip(tov.ZONES, [(r, c) for r in range(3) for c in range(3)])
        if ink(cell(frame, row, col)) == 0
    ]
    assert empty == [], f"зоны без текста: {empty}"


async def test_p2_safe_margins_are_respected(source, tmp_path):
    """П2б. Ни одна надпись не прилипает к краю и не уходит под интерфейс."""
    structure = {
        "overlays": [corner(f"Ёё {i}", zone) for i, zone in enumerate(tov.ZONES)]
    }
    frame = gray(await render(source, structure, tmp_path), 4)

    assert ink(frame[:, :MARGIN_X]) == 0, "текст залез в левое поле"
    assert ink(frame[:, IG_WIDTH - MARGIN_X :]) == 0, "текст залез в правое поле"
    assert ink(frame[:MARGIN_TOP]) == 0, "текст выше верхнего поля"
    assert ink(frame[IG_HEIGHT - MARGIN_BOTTOM :]) == 0, "текст ушёл под интерфейс площадки"


# --- П3: тайминг ------------------------------------------------------------


async def test_p3_overlay_shows_only_inside_its_window(source, tmp_path):
    """П3. start=2, end=5: на 1-й секунде пусто, на 3-й текст, на 6-й пусто."""
    structure = {
        "overlays": [corner("ВИДНО", "center", startSec=2, endSec=5)]
    }
    video = await render(source, structure, tmp_path)

    assert ink(gray(video, 1)) == 0, "надпись появилась раньше времени"
    assert ink(gray(video, 3)) > 500, "надписи нет внутри окна показа"
    assert ink(gray(video, 6)) == 0, "надпись осталась после окна"


# --- П4: качество и один проход --------------------------------------------


async def test_p4_valid_file_gets_exactly_one_pass_without_noise(
    source, tmp_path, monkeypatch
):
    """П4. Один прогон ffmpeg, без микрошума и без лишней нормализации."""
    commands: list[list[str]] = []
    original = ff.run

    async def spy(cmd, timeout=300, what="ffmpeg"):
        commands.append(cmd)
        return await original(cmd, timeout=timeout, what=what)

    monkeypatch.setattr(ff, "run", spy)

    video = await render(source, {"overlays": [corner("Один проход", "bottom-center")]}, tmp_path)

    assert len(commands) == 1, f"проходов кодирования {len(commands)}, а не один"
    joined = " ".join(commands[0])
    assert NOISE_FILTER not in joined, "в базовый маршрут просочился микрошум"
    assert "noise=" not in joined
    assert "scale=" not in joined, "валидный файл незачем нормализовать заново"

    info = await ff.probe(video)
    assert (info.width, info.height) == (IG_WIDTH, IG_HEIGHT)
    assert info.video_codec == "h264"
    assert info.audio_codec == "aac"
    assert ff.validate_for_instagram(info) == []

    head = video.read_bytes()
    assert head.find(b"moov") < head.find(b"mdat"), "moov не в начале файла"


async def test_p4_invalid_file_normalizes_in_the_same_pass(
    wide_source, tmp_path, monkeypatch
):
    """П4б. Кривой вход — по-прежнему один проход: нормализация и текст вместе."""
    commands: list[list[str]] = []
    original = ff.run

    async def spy(cmd, timeout=300, what="ffmpeg"):
        commands.append(cmd)
        return await original(cmd, timeout=timeout, what=what)

    monkeypatch.setattr(ff, "run", spy)

    video = await render(wide_source, {"overlays": [corner("Ёё", "center")]}, tmp_path)

    assert len(commands) == 1
    joined = " ".join(commands[0])
    assert f"scale={IG_WIDTH}" in joined, "нормализация не попала в проход"
    assert NOISE_FILTER not in joined

    info = await ff.probe(video)
    assert (info.width, info.height) == (IG_WIDTH, IG_HEIGHT)


# --- П5: нижняя треть -------------------------------------------------------


async def test_p5_lower_third_draws_both_lines(source, tmp_path):
    """П5. Имя и роль — две строки внизу, не наложены друг на друга."""
    structure = {
        "overlays": [
            {
                "type": "lower_third", "text": "Иван Петров", "subtitle": "эксперт",
                "zone": "bottom-left", "startSec": 0, "endSec": DURATION,
                "stylePreset": "Нижняя треть деловая",
            }
        ]
    }
    frame = gray(await render(source, structure, tmp_path), 4)

    rows = np.where((frame > INK).any(axis=1))[0]
    assert rows.size, "нижняя треть не нарисовалась"

    # Между строками есть пустая полоса — значит это две строки, а не каша.
    filled = sorted(set(rows.tolist()))
    gaps = [b - a for a, b in zip(filled, filled[1:]) if b - a > 1]
    assert gaps, "строки слиплись в одну"

    assert filled[0] > IG_HEIGHT // 2, "подпись спикера должна быть внизу кадра"
    assert filled[-1] < IG_HEIGHT - MARGIN_BOTTOM


async def test_p5_lower_third_stays_at_the_bottom(tmp_path):
    """П5б. Нижняя треть игнорирует строку зоны, но слушается колонки.

    Подпись спикера посреди кадра — это уже не нижняя треть, поэтому строка
    зоны здесь намеренно не действует.
    """
    overlays = tov.from_structure(
        {
            "overlays": [
                {
                    "type": "lower_third", "text": "Иван Петров", "zone": "top-right",
                    "startSec": 0, "endSec": DURATION,
                }
            ]
        }
    )
    filters = tov.build_text_filters(overlays, tmp_path, duration=DURATION)

    assert f"y=h-{MARGIN_BOTTOM}" in filters[0], "нижняя треть уехала наверх"
    assert "x=w-text_w-" in filters[0], "колонка зоны потерялась"


# --- П6: пресеты ------------------------------------------------------------


async def test_p6_presets_differ_visibly(tmp_path):
    """П6. Три пресета дают три разных набора параметров рисования."""
    names = ["Минимал белый", "Плашка тёмная", "Крупный жёлтый акцент"]
    built = []
    for index, preset in enumerate(names):
        overlays = tov.from_structure(
            {"overlays": [{"text": "Один и тот же текст", "zone": "center",
                           "startSec": 0, "endSec": 5, "stylePreset": preset}]}
        )
        built.append(tov.build_text_filters(overlays, tmp_path / str(index), duration=5)[0])

    assert len(set(built)) == 3, "пресеты дали одинаковый результат"
    assert "box=1" not in built[0] and "borderw=" in built[0]  # минимал: без плашки
    assert "box=1" in built[1] and "boxcolor=black@0.62" in built[1]
    assert "fontcolor=0xFACC15" in built[2] and "fontsize=88" in built[2]


async def test_p6_overrides_beat_the_preset(tmp_path):
    """П6б. Цвет и размер поверх пресета применяются поштучно."""
    overlays = tov.from_structure(
        {"overlays": [{"text": "Своё", "zone": "center", "startSec": 0, "endSec": 5,
                       "stylePreset": "Плашка тёмная", "color": "0xFF0000", "fontSize": 120}]}
    )
    built = tov.build_text_filters(overlays, tmp_path, duration=5)[0]

    assert "fontcolor=0xFF0000" in built
    assert "fontsize=120" in built
    # Подложка пресета при этом никуда не делась.
    assert "boxcolor=black@0.62" in built


# --- П7: fade ---------------------------------------------------------------


async def test_p7_fade_is_gradual(source, tmp_path):
    """П7. Появление и исчезновение идут ступенями, а не скачком."""
    structure = {
        "overlays": [
            corner("ПЛАВНО", "center", startSec=2, endSec=6, fadeIn=True, fadeOut=True)
        ]
    }
    video = await render(source, structure, tmp_path)

    rising = [float(gray(video, t).mean()) for t in (2.05, 2.25, 2.45)]
    falling = [float(gray(video, t).mean()) for t in (5.55, 5.75, 5.95)]

    assert rising[0] < rising[1] < rising[2], f"появление не плавное: {rising}"
    assert falling[0] > falling[1] > falling[2], f"исчезновение не плавное: {falling}"


async def test_p7_without_fade_there_is_no_alpha(tmp_path):
    """П7б. Без флагов прозрачность не навязывается."""
    overlays = tov.from_structure(
        {"overlays": [corner("Резко", "center", startSec=1, endSec=3)]}
    )
    assert "alpha=" not in tov.build_text_filters(overlays, tmp_path, duration=5)[0]


# --- П8: регрессия ----------------------------------------------------------


async def test_p8_base_without_overlays_is_untouched_as_before(source, tmp_path, monkeypatch):
    """П8. Этап 0 не пострадал: валидный файл без надписей не перекодируется."""
    commands: list[list[str]] = []
    original = ff.run

    async def spy(cmd, timeout=300, what="ffmpeg"):
        commands.append(cmd)
        return await original(cmd, timeout=timeout, what=what)

    monkeypatch.setattr(ff, "run", spy)

    target = await render(source, {}, tmp_path, name="untouched")

    assert commands == [], "появился перекод там, где его не было"
    assert target.read_bytes() == source.read_bytes()


async def test_p8_full_route_still_carries_its_noise(source, tmp_path, monkeypatch):
    """П8б. Полный монтаж работает как раньше и по-прежнему кладёт микрошум.

    Граница этапа проходит ровно здесь, и проверяется она настоящим прогоном
    `compose_video`, а не чтением исходника: разбор текста модуля спотыкается
    о собственные комментарии и доказывает не то.
    """
    from app.services.composer import compose_video

    commands: list[list[str]] = []
    original = ff.run

    async def spy(cmd, timeout=300, what="ffmpeg"):
        commands.append(cmd)
        return await original(cmd, timeout=timeout, what=what)

    monkeypatch.setattr(ff, "run", spy)

    target = tmp_path / "full.mp4"
    await compose_video(
        source_path=source,
        structure={},
        target_path=target,
        workdir=tmp_path / "work_full",
        variables={},
    )

    joined = " ".join(" ".join(cmd) for cmd in commands)
    assert NOISE_FILTER in joined, "полный маршрут потерял микрошум"

    info = await ff.probe(target)
    assert (info.width, info.height) == (IG_WIDTH, IG_HEIGHT)
    assert ff.validate_for_instagram(info) == []


# --- П9: пустое и граничное -------------------------------------------------


async def test_p9_empty_overlays_behave_like_stage_zero(source, tmp_path, monkeypatch):
    """П9. Пустой список надписей — ролик проходит как в этапе 0."""
    commands: list[list[str]] = []
    original = ff.run

    async def spy(cmd, timeout=300, what="ffmpeg"):
        commands.append(cmd)
        return await original(cmd, timeout=timeout, what=what)

    monkeypatch.setattr(ff, "run", spy)

    target = await render(source, {"overlays": []}, tmp_path, name="empty")

    assert commands == []
    assert target.read_bytes() == source.read_bytes()


async def test_p9_window_beyond_the_clip_is_clamped(source, tmp_path):
    """П9б. `end_sec` за концом ролика обрезается по длине, а не роняет проход."""
    structure = {"overlays": [corner("За краем", "center", startSec=6, endSec=999)]}

    video = await render(source, structure, tmp_path)

    assert video.exists()
    assert ink(gray(video, 7)) > 500, "надпись должна быть видна до конца ролика"

    overlays = tov.from_structure(structure)
    built = tov.build_text_filters(overlays, tmp_path / "f", duration=DURATION)
    assert f"between(t,6.000,{DURATION}.000)" in built[0]


async def test_p9_window_entirely_past_the_clip_is_dropped(tmp_path):
    """П9в. Надпись, целиком выпавшая за ролик, просто не рисуется."""
    overlays = tov.from_structure(
        {"overlays": [corner("Поздно", "center", startSec=50, endSec=60)]}
    )
    assert tov.build_text_filters(overlays, tmp_path, duration=DURATION) == []


async def test_p9_blank_and_broken_entries_are_skipped(tmp_path):
    """П9г. Пустой текст, мусор в списке и перевёрнутое окно не ломают сборку."""
    overlays = tov.from_structure(
        {
            "overlays": [
                {"text": "   ", "zone": "center", "startSec": 0, "endSec": 5},
                "не словарь",
                {"text": "Конец раньше начала", "zone": "center", "startSec": 5, "endSec": 2},
                corner("Нормальная", "center", startSec=0, endSec=4),
            ]
        }
    )
    filters = tov.build_text_filters(overlays, tmp_path, duration=DURATION)

    assert len(filters) == 1
    assert "tov" in filters[0]


# --- разбор структуры -------------------------------------------------------


async def test_structure_accepts_both_spellings():
    """camelCase от фронтенда и snake_case из ТЗ читаются одинаково."""
    camel = tov.from_structure(
        {"overlays": [{"text": "А", "zone": "center", "startSec": 1, "endSec": 4,
                       "stylePreset": "Плашка тёмная", "fadeIn": True, "fontSize": 50}]}
    )[0]
    snake = tov.from_structure(
        {"overlays": [{"text": "А", "zone": "center", "start_sec": 1, "end_sec": 4,
                       "style_preset": "Плашка тёмная", "fade_in": True, "font_size": 50}]}
    )[0]

    assert camel == snake


async def test_unknown_zone_and_preset_fall_back():
    """Неизвестная зона и неизвестный пресет не роняют монтаж."""
    overlay = tov.from_structure(
        {"overlays": [{"text": "А", "zone": "нет-такой", "startSec": 0, "endSec": 2,
                       "stylePreset": "Такого пресета нет"}]}
    )[0]

    assert overlay.zone == tov.DEFAULT_ZONE
    assert overlay.style() == tov.PRESETS[tov.DEFAULT_PRESET]
