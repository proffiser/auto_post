"""Монтаж (ТЗ 2.1-2.2): настоящий прогон ffmpeg.

Здесь, в отличие от остальных тестов, конвейер запускается по-настоящему —
поэтому исходник генерируется через lavfi, а пресет x264 в conftest переключён
на ultrafast. Без ffmpeg в системе модуль пропускается целиком.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

from app.services import ffmpeg as ff
from app.services.composer import ComposeError, compose_video
from app.services.overlays import (
    Overlay,
    build_overlay_filters,
    overlays_from_scenes,
)
from app.services import subtitles
from app.services.subtitles import build_ass, even_timings

pytestmark = [
    pytest.mark.real_ffmpeg,
    pytest.mark.skipif(not ff.ffmpeg_available(), reason="ffmpeg не установлен"),
]

SOURCE_SECONDS = 8


def test_vertical_fill_filter_crops_wide_source_without_padding() -> None:
    fitted = ff.normalize_filter(fit_mode="contain")
    filled = ff.normalize_filter(fit_mode="cover")
    assert "force_original_aspect_ratio=decrease,pad=1080:1920" in fitted
    assert "force_original_aspect_ratio=increase,crop=1080:1920" in filled
    assert "pad=" not in filled


@pytest.fixture(scope="module")
def sample_video(tmp_path_factory) -> Path:
    """Исходник 640×360 со звуком — то, что загрузил бы пользователь."""
    path = tmp_path_factory.mktemp("source") / "source.mp4"
    subprocess.run(
        [
            ff.ffmpeg_bin(),
            "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=30:duration={SOURCE_SECONDS}",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={SOURCE_SECONDS}",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", "-y", str(path),
        ],
        capture_output=True,
        check=True,
        timeout=120,
    )
    return path


def scene(index: int, start: float, end: float, **extra) -> dict:
    return {
        "id": f"s{index}",
        "title": f"Сцена {index}",
        "startSec": start,
        "endSec": end,
        "type": extra.pop("type", "text_over_video"),
        "text": extra.pop("text", ""),
        "position": extra.pop("position", "bottom"),
        "style": extra.pop("style", "Стиль 1"),
        "animation": extra.pop("animation", "fade"),
        **extra,
    }


AUDIO_OFF = {
    "musicTag": "none",
    "musicVolume": 0.3,
    "voiceoverEnabled": False,
    "voiceoverText": "",
    "voiceId": "ru_male_1",
    "subtitlesEnabled": False,
    "subtitlesStyle": "Крупные белые",
}


async def test_single_scene_gives_instagram_ready_file(sample_video, tmp_path):
    structure = {"scenes": [scene(1, 0, 6, text="ПРИВЕТ")], "audio": AUDIO_OFF}

    result = await compose_video(
        source_path=sample_video,
        structure=structure,
        target_path=tmp_path / "out.mp4",
        workdir=tmp_path / "work",
    )

    info = await ff.probe(result)
    assert ff.validate_for_instagram(info) == []
    assert (info.width, info.height) == (ff.IG_WIDTH, ff.IG_HEIGHT)
    assert info.video_codec == "h264"
    assert info.audio_codec == "aac"
    assert info.duration == pytest.approx(6, abs=0.5)


async def test_workdir_is_removed(sample_video, tmp_path):
    workdir = tmp_path / "work"
    await compose_video(
        source_path=sample_video,
        structure={"scenes": [scene(1, 0, 5)], "audio": AUDIO_OFF},
        target_path=tmp_path / "out.mp4",
        workdir=workdir,
    )

    assert not workdir.exists()


async def test_scenes_are_cut_and_concatenated(sample_video, tmp_path):
    """Три сцены с переходом: длительность равна сумме кусков минус растворения."""
    structure = {
        "scenes": [
            scene(1, 0, 3, text="ОДИН"),
            scene(2, 3, 6, text="ДВА", type="transition"),
            scene(3, 6, 8, text="ТРИ", animation="slide_up"),
        ],
        "audio": AUDIO_OFF,
    }

    result = await compose_video(
        source_path=sample_video,
        structure=structure,
        target_path=tmp_path / "out.mp4",
        workdir=tmp_path / "work",
    )

    info = await ff.probe(result)
    # 3 + 3 + 2 секунды минус два перехода (0.05с и 0.35с).
    assert info.duration == pytest.approx(7.6, abs=0.6)
    assert ff.validate_for_instagram(info) == []


@pytest.mark.parametrize(
    "animation", ["fade", "slide_left", "slide_up", "zoom", "typewriter", "none"]
)
async def test_every_animation_renders(sample_video, tmp_path, animation):
    """Каждая анимация из редактора должна пережить ffmpeg.

    Проверка дешёвая по смыслу, но важная: ошибка в выражении фильтра
    роняет весь монтаж, а увидеть её можно только на настоящем прогоне.
    """
    structure = {
        "scenes": [scene(1, 0, 4, text="ТЕКСТ СЦЕНЫ", animation=animation)],
        "audio": AUDIO_OFF,
    }

    result = await compose_video(
        source_path=sample_video,
        structure=structure,
        target_path=tmp_path / f"{animation}.mp4",
        workdir=tmp_path / f"work_{animation}",
    )

    assert result.exists() and result.stat().st_size > 0


async def test_music_from_library_is_mixed(sample_video, tmp_path, monkeypatch):
    from app.services import composer

    track = tmp_path / "track.mp3"
    subprocess.run(
        [
            ff.ffmpeg_bin(), "-f", "lavfi", "-i", "sine=frequency=220:duration=3",
            "-y", str(track),
        ],
        capture_output=True, check=True, timeout=60,
    )
    monkeypatch.setattr(composer, "_find_music", lambda tag: track if tag == "energetic" else None)

    structure = {
        "scenes": [scene(1, 0, 5)],
        "audio": {**AUDIO_OFF, "musicTag": "energetic", "musicVolume": 0.4},
    }
    result = await compose_video(
        source_path=sample_video,
        structure=structure,
        target_path=tmp_path / "out.mp4",
        workdir=tmp_path / "work",
    )

    info = await ff.probe(result)
    assert info.has_audio
    # Музыка короче ролика, но зациклена — звук не должен обрываться раньше видео.
    assert info.duration == pytest.approx(5, abs=0.5)


async def test_burned_subtitles_do_not_break_render(sample_video, tmp_path, monkeypatch):
    """Субтитры строятся по озвучке; сам синтез в тесте подменён."""
    from app.services import composer

    voice = tmp_path / "voice.mp3"
    subprocess.run(
        [
            ff.ffmpeg_bin(), "-f", "lavfi", "-i", "sine=frequency=330:duration=4",
            "-y", str(voice),
        ],
        capture_output=True, check=True, timeout=60,
    )

    async def fake_tts(text, voice_id, output_path):
        shutil.copyfile(voice, output_path)
        return output_path

    monkeypatch.setattr(composer, "synthesize_speech", fake_tts)

    structure = {
        "scenes": [scene(1, 0, 5)],
        "audio": {
            **AUDIO_OFF,
            "voiceoverEnabled": True,
            "voiceoverText": "Получи бонус прямо сейчас и не думай долго",
            "subtitlesEnabled": True,
            "subtitlesStyle": "Плашка снизу",
        },
    }
    result = await compose_video(
        source_path=sample_video,
        structure=structure,
        target_path=tmp_path / "out.mp4",
        workdir=tmp_path / "work",
    )

    assert (await ff.probe(result)).has_audio


async def test_missing_source_is_reported(tmp_path):
    with pytest.raises(ComposeError, match="не найден"):
        await compose_video(
            source_path=tmp_path / "нет-такого.mp4",
            structure={"scenes": [], "audio": AUDIO_OFF},
            target_path=tmp_path / "out.mp4",
            workdir=tmp_path / "work",
        )


async def test_broken_source_is_reported(tmp_path):
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"\x00" * 2048)

    with pytest.raises(ComposeError, match="видео-дорожк"):
        await compose_video(
            source_path=broken,
            structure={"scenes": [], "audio": AUDIO_OFF},
            target_path=tmp_path / "out.mp4",
            workdir=tmp_path / "work",
        )


# ── Чистые функции: ffmpeg не нужен ─────────────────────────────────────────


def test_validation_lists_problems():
    good = ff.MediaInfo(
        duration=30, width=1080, height=1920, fps=30,
        video_codec="h264", audio_codec="aac", size_mb=12,
    )
    assert ff.validate_for_instagram(good) == []

    bad = ff.MediaInfo(
        duration=200, width=720, height=1280, fps=60,
        video_codec="vp9", audio_codec="opus", size_mb=300,
    )
    problems = " ".join(ff.validate_for_instagram(bad))
    assert "vp9" in problems
    assert "720x1280" in problems
    assert "60" in problems
    assert "opus" in problems
    assert "длительность" in problems
    assert "размер" in problems


def test_scenes_without_text_give_no_overlays():
    scenes = [
        scene(1, 0, 3, text=""),
        scene(2, 3, 6, text="Виден", type="video_only"),
        scene(3, 6, 8, text="Виден"),
    ]

    overlays = overlays_from_scenes(scenes)

    assert [o.text for o in overlays] == ["Виден"]
    assert overlays[0].start == 6


def test_overlay_filters_carry_style_and_window(tmp_path):
    overlays = [
        Overlay(text="Первая\nВторая", start=1, end=4, position="center", style="Стиль 1")
    ]

    filters = build_overlay_filters(overlays, tmp_path)

    assert len(filters) == 2
    assert "fontcolor=white" in filters[0]
    assert "fontcolor=0xFACC15" in filters[1]
    assert all("between(t,1.000,4.000)" in f for f in filters)
    # Текст уходит файлом — так кавычки и кириллица не ломают фильтр.
    assert "textfile=" in filters[0]
    assert (tmp_path / "ov0_0.txt").read_text(encoding="utf-8") == "Первая"


def test_typewriter_builds_one_filter_per_character(tmp_path):
    filters = build_overlay_filters(
        [Overlay(text="Бонус", start=0, end=3, animation="typewriter")], tmp_path
    )

    assert len(filters) == len("Бонус")


def test_even_timings_cover_the_whole_audio():
    timings = even_timings("раз два три четыре", duration=4)

    assert len(timings) == 4
    assert timings[0]["start"] == 0
    assert timings[-1]["end"] == pytest.approx(4)


def test_ass_has_style_and_events(tmp_path):
    path = build_ass(even_timings("раз два три", 3), tmp_path / "s.ass", "Жёлтые с обводкой")

    content = path.read_text(encoding="utf-8")
    assert "Style: Default" in content
    assert content.count("Dialogue:") == 3
    assert "&H0015CCFA" in content


# ── Субтитры: источник речи и тайминги ──────────────────────────────────────


def test_align_uses_known_words_with_recognized_timings():
    """Слова берём свои, тайминги — распознанные: распознаватель ошибается
    на редких словах, а текст пользователя точен."""
    recognized = [
        {"word": "Получисто", "start": 0.0, "end": 0.8},
        {"word": "фреспинов", "start": 0.8, "end": 1.3},
    ]

    aligned = subtitles.align("Получи сто", recognized)

    # Слов меньше, чем распознано, — раскладываем по промежутку речи.
    assert [w["word"] for w in aligned] == ["Получи", "сто"]
    assert aligned[0]["start"] == 0.0
    assert aligned[-1]["end"] == pytest.approx(1.3)


def test_align_matches_word_to_word_when_counts_agree():
    recognized = [
        {"word": "распознано", "start": 0.0, "end": 0.5},
        {"word": "неточно", "start": 0.7, "end": 1.2},
    ]

    aligned = subtitles.align("верное слово", recognized)

    assert aligned == [
        {"word": "верное", "start": 0.0, "end": 0.5},
        # Пауза между словами сохранилась — в этом и смысл распознавания.
        {"word": "слово", "start": 0.7, "end": 1.2},
    ]


def test_word_timings_fall_back_to_even_distribution(monkeypatch, tmp_path):
    """Без распознавателя текст раскладывается равномерно."""
    monkeypatch.setattr(subtitles, "_whisper_timings", lambda path, text: [])

    timings = subtitles.word_timings(tmp_path / "нет.mp3", "раз два три четыре", 4.0)

    assert [w["word"] for w in timings] == ["раз", "два", "три", "четыре"]
    assert timings[-1]["end"] == pytest.approx(4.0)


async def test_subtitles_come_from_the_video_when_there_is_no_voiceover(
    sample_video, tmp_path, monkeypatch
):
    """Ролик со своей речью получает субтитры без нашей озвучки."""
    from app.services import composer

    recognized = [
        {"word": "речь", "start": 0.4, "end": 0.9},
        {"word": "из", "start": 0.9, "end": 1.1},
        {"word": "ролика", "start": 1.1, "end": 1.6},
    ]
    monkeypatch.setattr(composer, "source_timings", lambda path: recognized)

    structure = {
        "scenes": [scene(1, 0, 5)],
        "audio": {**AUDIO_OFF, "subtitlesEnabled": True},
    }
    result = await compose_video(
        source_path=sample_video,
        structure=structure,
        target_path=tmp_path / "out.mp4",
        workdir=tmp_path / "work",
    )

    assert (await ff.probe(result)).has_video


async def test_no_recognizer_means_no_subtitles(sample_video, tmp_path, monkeypatch):
    """Без распознавателя расшифровывать ролик нечем — молча не выдумываем."""
    from app.services import composer

    monkeypatch.setattr(composer, "subtitles_available", lambda: False)
    called: list[int] = []
    monkeypatch.setattr(composer, "source_timings", lambda path: called.append(1) or [])

    await compose_video(
        source_path=sample_video,
        structure={
            "scenes": [scene(1, 0, 5)],
            "audio": {**AUDIO_OFF, "subtitlesEnabled": True},
        },
        target_path=tmp_path / "out.mp4",
        workdir=tmp_path / "work",
    )

    assert called == []
