"""Субтитры (ТЗ 2.2): тайминги слов → ASS → вжигание фильтром ass.

Перенос `tg_bot/services/subtitle_generator.py` из insta_auto_men. Отличия:

* faster-whisper подключается, только если установлен. У нас текст озвучки
  известен заранее (его ввёл пользователь), поэтому запасной вариант —
  равномерное распределение слов по реальной длительности аудио — даёт
  осмысленные субтитры, а не заглушку. В исходном проекте текст генерировался
  на лету, там Whisper был обязателен;
* три стиля вместо одного — ровно те, что предлагает редактор.
"""

import re
from pathlib import Path

from loguru import logger

from app.core.config import settings

MODULE = "video_processing"

WORDS_PER_LINE = 4
# Ниже этой доли распознанных слов считаем транскрипцию сломанной и
# откатываемся на равномерное распределение (защита из исходника).
MIN_COVERAGE = 0.5
MAX_WORD_SEC = 3.0

_GARBAGE = re.compile(r"[0-9A-Za-zÀ-ÿĀ-ɏ]")
_LATIN_ONLY = re.compile(r"[A-Za-z\W_-]+")

# Стили субтитров из редактора → параметры строки Style в ASS.
# Цвета в ASS записываются как &HBBGGRR.
STYLES: dict[str, dict[str, str]] = {
    "Крупные белые": {
        "primary": "&H00FFFFFF",
        "outline_colour": "&H00000000",
        "back": "&H80000000",
        "border_style": "1",
        "outline": "3",
        "fontsize": "72",
    },
    "Жёлтые с обводкой": {
        "primary": "&H0015CCFA",
        "outline_colour": "&H00000000",
        "back": "&H80000000",
        "border_style": "1",
        "outline": "4",
        "fontsize": "72",
    },
    "Плашка снизу": {
        "primary": "&H00FFFFFF",
        "outline_colour": "&HB0000000",
        "back": "&HB0000000",
        # BorderStyle=3 рисует непрозрачную плашку под текстом.
        "border_style": "3",
        "outline": "8",
        "fontsize": "62",
    },
}
DEFAULT_STYLE = "Крупные белые"


def word_timings(audio_path: Path, text: str, duration: float) -> list[dict]:
    """Тайминги слов нашей озвучки.

    Слова берём из текста пользователя, а не из распознавания: текст известен
    точно, а распознаватель ошибается на редких словах — «фриспинов» у него
    легко превращается в «фреспинов», и эта опечатка уедет на экран. От
    распознавания нужны только тайминги: они знают, где говорящий сделал паузу.

    Whisper недоступен — раскладываем текст равномерно по длительности.
    """
    recognized = _whisper_timings(audio_path, text)
    if not recognized:
        return even_timings(text, duration)
    return align(text, recognized) or even_timings(text, duration)


def align(text: str, timings: list[dict]) -> list[dict]:
    """Наложить известный текст на распознанные тайминги.

    Слово в слово — когда счёт совпал. Иначе раскладываем текст по промежутку
    реальной речи: границы фразы известны от распознавания, а внутри делим
    поровну. Это точнее равномерного распределения по всему файлу, потому что
    синтезированная речь начинается и заканчивается тишиной.
    """
    words = (text or "").split()
    if not words or not timings:
        return []

    if len(words) == len(timings):
        return [
            {"word": word, "start": timing["start"], "end": timing["end"]}
            for word, timing in zip(words, timings)
        ]

    start = float(timings[0]["start"])
    end = float(timings[-1]["end"])
    span = end - start
    if span <= 0:
        return []

    step = span / len(words)
    return [
        {"word": word, "start": start + index * step, "end": start + (index + 1) * step}
        for index, word in enumerate(words)
    ]


def source_timings(media_path: Path, language: str | None = "ru", allow_latin: bool = False,
                   strict: bool = False) -> list[dict]:
    """Тайминги речи из самого ролика.

    Здесь запасного варианта нет: что говорят в загруженном видео, мы не
    знаем — без распознавания субтитры взять неоткуда.
    """
    return _whisper_timings(media_path, "", language=language, allow_latin=allow_latin, strict=strict)


def available() -> bool:
    """Установлен ли распознаватель речи."""
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        return False
    return True


def even_timings(text: str, duration: float) -> list[dict]:
    """Равномерное распределение слов по длительности озвучки."""
    words = (text or "").split()
    if not words or duration <= 0:
        return []
    per_word = duration / len(words)
    return [
        {"word": word, "start": i * per_word, "end": (i + 1) * per_word}
        for i, word in enumerate(words)
    ]


def _whisper_timings(audio_path: Path, text: str, language: str | None = "ru", allow_latin: bool = False,
                     strict: bool = False) -> list[dict]:
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        if strict:
            raise
        logger.bind(module=MODULE).debug(
            "Субтитры: faster-whisper не установлен — раскладываем текст равномерно"
        )
        return []

    model_name = settings.whisper_model
    try:
        model = WhisperModel(model_name, device="cpu", compute_type="int8")
        segments, _ = model.transcribe(
            str(audio_path),
            language=language,
            word_timestamps=True,
            initial_prompt=text[:500] if text else None,
            # Обрезает тишину: TTS добавляет 200-300мс в начало, и без VAD
            # Whisper выдумывает на ней слоги.
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 200},
        )
        raw = [
            {"word": word.word.strip(), "start": word.start, "end": word.end}
            for segment in segments
            for word in segment.words
        ]
    except Exception as e:  # noqa: BLE001 — субтитры не повод ронять монтаж
        if strict:
            raise
        logger.bind(module=MODULE).warning(f"Субтитры: Whisper не отработал ({e})")
        return []

    cleaned = [
        w for w in raw
        if w["word"]
        and (allow_latin or not _LATIN_ONLY.fullmatch(w["word"]))
        and (allow_latin or not _GARBAGE.search(w["word"]))
        and (w["end"] - w["start"]) <= MAX_WORD_SEC
    ]

    if not cleaned:
        logger.bind(module=MODULE).warning("Субтитры: распознать речь не удалось")
        return []

    # Проверка полноты имеет смысл, только когда текст известен заранее: для
    # речи из ролика сравнивать не с чем.
    if text:
        expected = max(len(text.split()), 1)
        if len(cleaned) / expected < MIN_COVERAGE:
            logger.bind(module=MODULE).warning(
                f"Субтитры: транскрипция распознала {len(cleaned)} слов из ~{expected} — "
                f"раскладываем текст равномерно"
            )
            return []

    return cleaned


def _ass_time(seconds: float) -> str:
    seconds = max(seconds, 0.0)
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    centis = int((seconds % 1) * 100)
    return f"{hours}:{minutes:02d}:{secs:02d}.{centis:02d}"


def build_ass(timings: list[dict], output_path: Path, style_name: str = DEFAULT_STYLE) -> Path | None:
    """ASS-файл: на экране до четырёх последних слов, текущее — впереди."""
    if not timings:
        return None

    style = STYLES.get(style_name, STYLES[DEFAULT_STYLE])
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "PlayResX: 1080\n"
        "PlayResY: 1920\n"
        "ScaledBorderAndShadow: yes\n"
        "\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, "
        "ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
        "MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,Arial,{style['fontsize']},{style['primary']},&H000000FF,"
        f"{style['outline_colour']},{style['back']},-1,0,0,0,100,100,0,0,"
        f"{style['border_style']},{style['outline']},0,2,60,60,160,1\n"
        "\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    events: list[str] = []
    for index, current in enumerate(timings):
        group = timings[max(0, index - (WORDS_PER_LINE - 1)) : index + 1]
        line = " ".join(word["word"] for word in group)
        events.append(
            f"Dialogue: 0,{_ass_time(current['start'])},{_ass_time(current['end'])},"
            f"Default,,0,0,0,,{line}"
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    logger.bind(module=MODULE).info(f"Субтитры: {len(events)} реплик → {output_path.name}")
    return output_path


def build_creative_ass(timings: list[dict], output_path: Path, style_name: str, *, hook_end: float = 0) -> Path | None:
    """Distinct grouping, placement, highlighting and animation for creative edits."""
    if not timings or style_name == "NONE":
        return None
    build_ass(timings, output_path, DEFAULT_STYLE)
    header = output_path.read_text(encoding="utf-8").split("Dialogue:",1)[0]
    settings = {"MINIMAL":(5,48,2,200),"BOLD":(3,76,5,0),"BOXED":(4,60,2,220),
                "KARAOKE":(4,64,2,280),"HIGHLIGHT":(4,70,5,0),"MEME":(6,82,8,290)}
    size,font,alignment,margin = settings.get(style_name,settings["BOLD"])
    events = []
    for pos in range(0,len(timings),size):
        group = timings[pos:pos+size]
        # ASS control characters from transcripts must remain plain text.
        words = [str(w["word"]).replace("\\", "").replace("{", "").replace("}", "").replace("\n"," ") for w in group]
        # Keep top captions below the video while its opening hook is visible.
        event_alignment = 2 if alignment == 8 and group[0]['start'] < hook_end else alignment
        event_margin = 280 if event_alignment != alignment else margin
        prefix = f"{{\\an{event_alignment}\\fs{font}\\bord3\\shad0}}"
        if style_name == "KARAOKE":
            text = " ".join(f"{{\\kf{max(1,round((w['end']-w['start'])*100))}}}{value}" for w,value in zip(group,words))
        elif style_name == "HIGHLIGHT":
            text = " ".join(words[:-1])+" {\\c&H00FFFF&}"+words[-1]
        elif style_name == "MEME":
            text = " ".join(words).upper()
            prefix += "{\\fad(100,100)\\fscx90\\fscy90\\t(0,130,\\fscx100\\fscy100)}"
        elif style_name == "BOXED":
            text = " ".join(words)
            prefix += "{\\bord10\\3c&H202020&}"
        else:
            text = " ".join(words)
            if style_name == "BOLD": prefix += "{\\b1\\fad(70,70)}"
        events.append(f"Dialogue: 0,{_ass_time(group[0]['start'])},{_ass_time(group[-1]['end'])},Default,,0,0,{event_margin},,{prefix}{text}")
    output_path.write_text(header+"\n".join(events)+"\n",encoding="utf-8")
    return output_path
