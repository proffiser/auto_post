"""Монтаж ролика (ТЗ 2.1). Два независимых маршрута.

`compose_video` — полный монтаж по структуре проекта. Порядок шагов взят из
ТЗ дословно: нарезка фрагментов → склейка (xfade с откатом на demuxer) →
текст-оверлеи → музыка → 1080×1920 → микрошум → валидация и авто-фикс.

`process_base` — базовый рендер: приведение к формату Reels и, если они
заданы, оверлеи — надписи и картинки. Ноль или один проход кодирования, без
нарезки и без шума. Нужен там, где ролик не монтируют, а готовят под площадку.

Кирпичи ffmpeg — в `ffmpeg.py` (перенос из insta_auto_men), надписи полного
монтажа — в `overlays.py`, надписи базового маршрута (зоны, плашки, нижняя
треть) — в `text_overlays.py`, картинки поверх кадра (логотип, баннер) — в
`image_overlays.py`, движущиеся оверлеи (бегущая строка, прогресс-бар) — в
`motion_overlays.py`, озвучка и субтитры — в `tts.py`/`subtitles.py`.

Все промежуточные файлы живут в отдельной папке и удаляются в `finally`.
"""

import asyncio
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from app.services import ffmpeg as ff
from app.services import image_overlays
from app.services import motion_overlays
from app.services import templating
from app.services import text_overlays
from app.services.image_overlays import Asset, ImageOverlay, MissingAsset
from app.services.motion_overlays import PreparedTicker, ProgressBar
from app.services.overlays import Overlay, build_overlay_filters, overlays_from_scenes
from app.services.storage import MUSIC_BUCKET, storage
from app.services.subtitles import (
    available as subtitles_available,
    build_ass,
    source_timings,
    word_timings,
)
from app.services.tts import synthesize_speech

MODULE = "video_processing"

# Длительность растворения между сценами и «стык впритык» для обычной смены.
DISSOLVE_SEC = 0.35
CUT_SEC = 0.05
# Микрошум-уникализация (ТЗ 2.1 п.7): 0.5% от диапазона яркости.
NOISE_FILTER = "noise=alls=3:allf=t"

MUSIC_SUFFIXES = (".mp3", ".m4a", ".aac", ".wav", ".ogg")

ProgressCallback = Callable[[int], Awaitable[None]]


class ComposeError(RuntimeError):
    """Монтаж не удался. Текст уходит пользователю в карточку проекта."""


@dataclass(slots=True)
class Fragment:
    """Кусок исходника: откуда взять и куда встанет в результате."""

    index: int
    source_start: float
    source_end: float
    path: Path
    duration: float = 0.0
    # Заполняется после склейки — начало фрагмента в готовом ролике.
    offset: float = 0.0
    dissolve_before: bool = False


async def compose_video(
    source_path: Path,
    structure: dict,
    target_path: Path,
    workdir: Path,
    progress: ProgressCallback | None = None,
    variables: dict[str, str] | None = None,
) -> Path:
    """Собрать ролик и вернуть путь к готовому файлу.

    `variables` — значения для надписей (ТЗ 6.3). Их собирает вызывающая
    задача: там известны и проект, и привязанный к нему аккаунт.
    """
    log = logger.bind(module=MODULE)
    if not source_path.exists():
        raise ComposeError(f"Исходный файл не найден: {source_path.name}")

    workdir.mkdir(parents=True, exist_ok=True)
    target_path.parent.mkdir(parents=True, exist_ok=True)

    async def report(value: int) -> None:
        if progress:
            await progress(value)

    try:
        source = await ff.probe(source_path)
        if not source.has_video:
            raise ComposeError("В файле нет видео-дорожки")

        await report(10)
        fragments = _plan_fragments(structure, source.duration)
        log.info(
            f"Монтаж: {len(fragments)} фрагмент(ов) из {source.duration:.1f}с исходника"
        )
        await _cut_fragments(source_path, fragments, workdir, has_audio=source.has_audio)

        await report(30)
        merged = await _concat(fragments, workdir)

        await report(45)
        audio = structure.get("audio") or {}
        voice_path = await _make_voiceover(audio, workdir)

        await report(60)
        subtitles_path = await _make_subtitles(audio, voice_path, source_path, workdir)

        await report(70)
        total = sum(f.duration for f in fragments) or source.duration
        music_path = _find_music(audio.get("musicTag"))
        await _render(
            merged=merged,
            fragments=fragments,
            structure=structure,
            variables=variables,
            target=target_path,
            workdir=workdir,
            voice_path=voice_path,
            music_path=music_path,
            music_volume=float(audio.get("musicVolume", 0.3) or 0),
            ducked_music_volume=float(audio.get("duckedMusicVolume", 0.12) or 0),
            subtitles_path=subtitles_path,
            duration=total,
        )

        await report(90)
        await _validate(target_path, workdir)
        await report(100)
        return target_path
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


async def process_base(
    source_path: Path,
    target_path: Path,
    workdir: Path,
    progress: ProgressCallback | None = None,
    structure: dict | None = None,
    assets: dict[str, Asset] | None = None,
) -> Path:
    """Базовая обработка: привести файл к формату Reels и наложить оверлеи.

    Отдельный маршрут, а не ветка внутри `compose_video`, и вот почему.
    Полный монтаж всегда нарезает фрагменты, склеивает их, гонит `_render` с
    графом фильтров и подмешивает микрошум-уникализацию — то есть даже при
    пустой структуре даёт два прохода кодирования и намеренную порчу картинки.
    Для «просто нормализовать под IG» это потеря качества на ровном месте.

    Здесь проходов ноль или один:

    * файл уже проходит `validate_for_instagram` — не перекодируем совсем,
      только переносим байты в бакет результата;
    * не проходит — один вызов `fix_for_instagram`, который сам содержит
      `normalize_filter()` (1080×1920 9:16), h264/yuv420p, aac и +faststart.
      Отдельного шага нормализации перед проверкой поэтому нет: он был бы
      тем самым лишним перекодом, ради отсутствия которого проверка и живёт.

    Микрошума в этом маршруте нет сознательно: он относится к уникализации
    перед постингом, а не к приведению формата, и вдобавок навязывал бы
    гарантированный перекод валидному файлу.

    **Оверлеи.** Если в `structure["overlays"]` что-то есть, к тому же
    единственному проходу добавляются надписи (`drawtext`, угловые плашки и
    нижняя треть — `text_overlays.py`) и картинки (`overlay` — логотип,
    водяной знак, баннер, `image_overlays.py`). Проходов по-прежнему один:
    валидный файл получает только оверлеи, невалидный — нормализацию и оверлеи
    одной фильтр-цепочкой. Ноль проходов остаётся только для ролика без
    оверлеев: нарисовать поверх кадра, не перекодировав его, нельзя.

    `assets` — пути к картинкам, разобранные по `asset_id`. Их приносит
    вызывающая задача: `asset_id` живёт в базе, а сюда база не ходит — тем же
    приёмом, что `variables` у `compose_video`.

    Режим отдельным значением `process_mode` под это не заводится: иначе
    каждый следующий вид наложения добавлял бы своё, и перечисление росло бы
    вместе с ветвлением. Состав обработки определяют данные.
    """
    log = logger.bind(module=MODULE)
    if not source_path.exists():
        raise ComposeError(f"Исходный файл не найден: {source_path.name}")

    workdir.mkdir(parents=True, exist_ok=True)
    target_path.parent.mkdir(parents=True, exist_ok=True)

    async def report(value: int) -> None:
        if progress:
            await progress(value)

    try:
        source = await ff.probe(source_path)
        if not source.has_video:
            raise ComposeError("В файле нет видео-дорожки")

        await report(20)
        problems = ff.validate_for_instagram(source)

        # Длительность перекодированием не лечится — обрезать ролик базовая
        # обработка не вправе, это уже монтаж. Если других претензий нет,
        # файл лучше отдать как есть и сказать об этом.
        fixable = [p for p in problems if "длительность" not in p]

        overlays = text_overlays.from_structure(structure)
        text_filters = (
            text_overlays.build_text_filters(overlays, workdir, duration=source.duration)
            if overlays
            else []
        )
        try:
            images = image_overlays.plan(
                image_overlays.from_structure(structure),
                assets or {},
                duration=source.duration,
            )
        except MissingAsset as e:
            # Ссылка в структуре есть, файла нет — это ошибка проекта, и она
            # должна дойти до карточки текстом, а не молчаливым отсутствием
            # логотипа в опубликованном ролике.
            raise ComposeError(str(e)) from e

        tickers = await motion_overlays.prepare_tickers(
            motion_overlays.tickers_from_structure(structure), workdir, source.duration
        )
        bars = motion_overlays.bars_from_structure(structure, source.duration)

        if text_filters or images or tickers or bars:
            return await _render_base_overlays(
                source_path=source_path,
                target_path=target_path,
                layers=_Layers(
                    text_filters=text_filters, images=images, tickers=tickers, bars=bars
                ),
                needs_normalize=bool(fixable),
                problems=problems,
                duration=source.duration,
                report=report,
            )

        if not fixable:
            if problems:
                log.warning(
                    f"Базовая обработка: {'; '.join(problems)} — "
                    f"перекодирование не поможет, отдаём исходник как есть"
                )
            else:
                log.info(
                    f"Базовая обработка: {source.resolution}, {source.duration:.1f}с, "
                    f"{source.size_mb:.1f} МБ — файл уже готов, перекод не нужен"
                )
            # Байт в байт: копия нужна только потому, что исходник лежит в
            # raw-бакете, а `processed_path` обязан указывать в processed.
            shutil.copyfile(source_path, target_path)
            await report(100)
            return target_path

        log.info(
            f"Базовая обработка: {'; '.join(problems)} — один проход нормализации"
        )
        await report(40)
        fixed = await ff.fix_for_instagram(source_path, workdir / "base.mp4")
        shutil.move(str(fixed), str(target_path))

        await report(90)
        result = await ff.probe(target_path)
        remaining = ff.validate_for_instagram(result)
        if remaining:
            log.warning(
                f"Базовая обработка: после нормализации осталось — {'; '.join(remaining)}"
            )
        else:
            log.info(
                f"Базовая обработка: {result.resolution}, {result.duration:.1f}с, "
                f"{result.size_mb:.1f} МБ — готово к публикации"
            )
        await report(100)
        return target_path
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


@dataclass(frozen=True, slots=True)
class _Layers:
    """Что рисуем поверх кадра за один проход.

    Свой тип, а не четыре аргумента подряд: слоёв стало столько, что читать
    вызов по позициям уже нельзя, а каждый следующий этап добавляет ещё один.
    """

    text_filters: list[str]
    images: list[tuple[ImageOverlay, Asset]]
    tickers: list[PreparedTicker]
    bars: list[ProgressBar]

    def summary(self) -> str:
        return (
            f"{len(self.text_filters)} надпис(и/ей), {len(self.images)} картин(ка/ок), "
            f"{len(self.tickers)} строк(а/и), {len(self.bars)} бар(ов)"
        )


async def _render_base_overlays(
    *,
    source_path: Path,
    target_path: Path,
    layers: _Layers,
    needs_normalize: bool,
    problems: list[str],
    duration: float,
    report: ProgressCallback,
) -> Path:
    """Один проход: при необходимости нормализация, затем все слои оверлеев.

    Граф, а не `-vf`. `drawtext` обходился простой цепочкой на одном потоке, но
    `overlay` берёт два входа, и как только к надписям добавились картинки,
    простого фильтра стало не хватать. Проход при этом остался один — ровно то,
    ради чего весь базовый маршрут и заведён. Подготовительные вызовы ffmpeg
    (замер строки, отрисовка ленты) сюда не входят: они работают с текстом, а
    не с видео, и кодированием не являются.

    Порядок слоёв снизу вверх: нормализация → картинки → бегущая строка →
    прогресс-бар → надписи. Текст поверх картинок, потому что подпись на
    баннере — обычное дело, а баннер поверх подписи — ошибка вёрстки. Бар
    выше строки: это индикатор у самой кромки кадра, его нельзя перекрывать.

    `-map` появился по той же причине: с `-filter_complex` ffmpeg перестаёт
    выбирать потоки сам. Звук отображается как `0:a?` — у ролика дорожки может
    и не быть, и вопросительный знак делает отображение необязательным вместо
    падения.

    Микрошум сюда не добавляется — он остаётся принадлежностью
    `compose_video`, см. `NOISE_FILTER`.
    """
    log = logger.bind(module=MODULE)

    inputs = [ff.ffmpeg_bin(), "-i", str(source_path)]
    parts: list[str] = []
    label = "0:v"
    # Нулевой вход занят роликом, дальше входы раздаются слоям по порядку.
    next_input = 1

    if needs_normalize:
        parts.append(f"[{label}]{ff.normalize_filter()}[norm]")
        label = "norm"

    image_inputs, image_parts, label = image_overlays.build_graph(
        layers.images, base_label=label, first_input=next_input, duration=duration
    )
    inputs += image_inputs
    parts += image_parts
    next_input += len(layers.images)

    ticker_inputs, ticker_parts, label = motion_overlays.build_ticker_graph(
        layers.tickers, base_label=label, first_input=next_input
    )
    inputs += ticker_inputs
    parts += ticker_parts
    next_input += len(layers.tickers)

    bar_inputs, bar_parts, label = motion_overlays.build_bar_graph(
        layers.bars, base_label=label, first_input=next_input, duration=duration
    )
    inputs += bar_inputs
    parts += bar_parts

    if layers.text_filters:
        parts.append(f"[{label}]{','.join(layers.text_filters)}[txt]")
        label = "txt"

    log.info(
        f"Базовая обработка: {layers.summary()}, "
        + (
            f"с нормализацией ({'; '.join(problems)})"
            if needs_normalize
            else "формат уже верный"
        )
        + " — один проход"
    )
    await report(40)
    await ff.run(
        [
            *inputs,
            "-filter_complex", ";".join(parts),
            "-map", f"[{label}]",
            "-map", "0:a?",
            *ff.ig_video_args(),
            *ff.ig_audio_args(),
            "-movflags", "+faststart",
            "-y", str(target_path),
        ],
        timeout=1800,
        what="базовый рендер с оверлеями",
    )

    await report(90)
    result = await ff.probe(target_path)
    remaining = ff.validate_for_instagram(result)
    if remaining:
        log.warning(f"Базовая обработка: после прохода осталось — {'; '.join(remaining)}")
    else:
        log.info(
            f"Базовая обработка: {result.resolution}, {result.duration:.1f}с, "
            f"{result.size_mb:.1f} МБ — готово к публикации"
        )
    await report(100)
    return target_path


def _plan_fragments(structure: dict, source_duration: float) -> list[Fragment]:
    """Сцены проекта → куски исходника.

    Сцены и есть фрагменты из ТЗ: мастер разложил по ним шаблон, а редактор
    дал пользователю поправить границы. Если сцен нет — берём ролик целиком.
    """
    scenes = list(structure.get("scenes") or [])
    fragments: list[Fragment] = []

    for index, scene in enumerate(scenes):
        start = float(scene.get("startSec", 0) or 0)
        end = float(scene.get("endSec", 0) or 0)
        if source_duration:
            start = min(start, source_duration)
            end = min(end, source_duration)
        if end - start < 0.1:
            continue
        fragments.append(
            Fragment(
                index=len(fragments),
                source_start=start,
                source_end=end,
                path=Path(),
                dissolve_before=bool(index and scenes[index - 1].get("type") == "transition"),
            )
        )

    if not fragments:
        fragments.append(
            Fragment(index=0, source_start=0.0, source_end=source_duration, path=Path())
        )
    return fragments


async def _cut_fragments(
    source_path: Path, fragments: list[Fragment], workdir: Path, *, has_audio: bool,
    fit_mode: str = "contain", crop_x: float = 0.5, audio_volume: float = 1,
    full_frame_background: bool = False,
    fade_in: bool = False, fade_out: bool = False,
) -> None:
    """Нарезать и сразу нормализовать каждый фрагмент.

    Нормализация до склейки — условие и xfade, и demuxer concat: у входов
    должны совпадать разрешение, sar, fps и timebase.
    """
    for fragment in fragments:
        output = workdir / f"frag{fragment.index:02d}.mp4"
        cmd = [ff.ffmpeg_bin(), "-ss", f"{fragment.source_start:.3f}"]
        if fragment.source_end > fragment.source_start:
            cmd += ["-to", f"{fragment.source_end:.3f}"]
        cmd += ["-i", str(source_path)]

        if has_audio:
            cmd += ["-map", "0:v:0", "-map", "0:a:0"]
        else:
            # Тишина нужна, чтобы у всех фрагментов была звуковая дорожка —
            # иначе склейка и сведение звука дальше по конвейеру разъедутся.
            cmd += [
                "-f", "lavfi",
                "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                "-map", "0:v:0", "-map", "1:a:0", "-shortest",
            ]

        if has_audio and audio_volume!=1:
            if not 0<=audio_volume<=1:raise ComposeError('Некорректная громкость фрагмента')
            cmd += ['-af',f'volume={audio_volume:.3f}']
        video_filter=ff.normalize_filter(fit_mode=fit_mode,crop_x=crop_x,
            full_frame_background=full_frame_background)
        # Fade through black without overlapping speech or shifting captions.
        fade=min(.12,(fragment.source_end-fragment.source_start)/4)
        if fade_in:video_filter+=f',fade=t=in:st=0:d={fade:.3f}'
        if fade_out:video_filter+=f',fade=t=out:st={max(0,fragment.source_end-fragment.source_start-fade):.3f}:d={fade:.3f}'
        cmd += [
            "-vf", video_filter,
            "-fps_mode", "cfr",
            *ff.ig_video_args(),
            *ff.ig_audio_args(),
            "-y", str(output),
        ]

        # 300 секунд не хватает: нарезка перекодирует фрагмент целиком, и на
        # четырёх ядрах с пресетом slow трёхминутный ролик занимает около
        # трёх минут даже без нагрузки. Замерено на боевом сервере
        # 07.09.2026: 20 секунд исходника кодируются за 19.5 с, то есть
        # примерно в реальном времени. Под нагрузкой лимит пробивался, и
        # пять роликов подряд упали на нарезке.
        await ff.run(cmd, timeout=900, what=f"нарезка фрагмента {fragment.index + 1}")
        fragment.path = output
        info = await ff.probe(output)
        # Container duration includes the AAC encoder tail. It must not move
        # the next edit or its captions beyond the final video frame.
        fragment.duration = info.video_duration or info.duration or (fragment.source_end - fragment.source_start)


async def _concat(fragments: list[Fragment], workdir: Path) -> Path:
    """Склеить фрагменты. Основной путь — xfade, запасной — demuxer."""
    if len(fragments) == 1:
        fragments[0].offset = 0.0
        return fragments[0].path

    try:
        return await _xfade_concat(fragments, workdir)
    except ff.FfmpegError as e:
        logger.bind(module=MODULE).warning(
            f"Монтаж: xfade не отработал ({e}) — склеиваем demuxer-ом без переходов"
        )
        return await _demuxer_concat(fragments, workdir)


async def _xfade_concat(fragments: list[Fragment], workdir: Path) -> Path:
    """Склейка через xfade: между сценами возможен растворяющийся переход.

    Заодно считаем реальное начало каждого фрагмента в результате: переходы
    съедают время, и надписи должны ехать вместе с ними.
    """
    inputs: list[str] = []
    for fragment in fragments:
        inputs += ["-i", str(fragment.path)]

    video_parts: list[str] = []
    audio_parts: list[str] = []
    fragments[0].offset = 0.0
    current_v = "0:v"
    current_a = "0:a"
    timeline = 0.0

    for index in range(1, len(fragments)):
        previous = fragments[index - 1]
        fade = DISSOLVE_SEC if fragments[index].dissolve_before else CUT_SEC
        # xfade падает, если переход не помещается в предыдущий поток.
        fade = min(fade, max(previous.duration - 0.2, 0.05))
        offset = timeline + previous.duration - fade

        video_label = f"v{index}"
        audio_label = f"a{index}"
        video_parts.append(
            f"[{current_v}][{index}:v]xfade=transition=fade:"
            f"duration={fade:.3f}:offset={offset:.3f}[{video_label}]"
        )
        audio_parts.append(
            f"[{current_a}][{index}:a]acrossfade=d={fade:.3f}:c1=tri:c2=tri[{audio_label}]"
        )
        current_v, current_a = video_label, audio_label
        timeline = offset
        fragments[index].offset = offset

    output = workdir / "merged.mp4"
    await ff.run(
        [
            ff.ffmpeg_bin(), *inputs,
            "-filter_complex", ";".join(video_parts + audio_parts),
            "-map", f"[{current_v}]",
            "-map", f"[{current_a}]",
            *ff.ig_video_args(),
            *ff.ig_audio_args(),
            "-y", str(output),
        ],
        timeout=900,
        what="склейка xfade",
    )
    return output


async def _demuxer_concat(fragments: list[Fragment], workdir: Path) -> Path:
    """Hard cuts on a shared decoded A/V timeline (legacy entry point).

    Packet-copy concatenation of independently encoded AAC clips accumulates
    priming/padding at each cut. Decode each clip, discard that padding, and
    trim/pad audio to exactly its video duration before joining the streams.
    """
    inputs: list[str] = []
    filters: list[str] = []
    labels: list[str] = []
    offset = 0.0
    for index, fragment in enumerate(fragments):
        inputs += ["-i", str(fragment.path)]
        fragment.offset = offset
        offset += fragment.duration
        length = f"{fragment.duration:.9f}"
        filters.append(f"[{index}:v]trim=duration={length},setpts=PTS-STARTPTS[v{index}]")
        filters.append(
            f"[{index}:a]aresample={ff.IG_AUDIO_RATE},apad,atrim=duration={length},"
            f"asetpts=N/SR/TB[a{index}]"
        )
        labels += [f"[v{index}]", f"[a{index}]"]
    filters.append("".join(labels) + f"concat=n={len(fragments)}:v=1:a=1[v][a]")

    output = workdir / "merged.mp4"
    await ff.run(
        [
            ff.ffmpeg_bin(), *inputs,
            "-filter_complex", ";".join(filters),
            "-map", "[v]", "-map", "[a]",
            *ff.ig_video_args(), *ff.ig_audio_args(), "-y", str(output),
        ],
        timeout=900,
        what="склейка синхронных фрагментов",
    )
    return output


async def _make_voiceover(audio: dict, workdir: Path) -> Path | None:
    if not audio.get("voiceoverEnabled"):
        return None
    text = (audio.get("voiceoverText") or "").strip()
    if not text:
        logger.bind(module=MODULE).info("Озвучка включена, но текст пуст — пропускаем")
        return None
    return await synthesize_speech(text, audio.get("voiceId"), workdir / "voiceover.mp3")


async def _make_subtitles(
    audio: dict, voice_path: Path | None, source_path: Path, workdir: Path
) -> Path | None:
    """Субтитры к ролику.

    Источник речи зависит от проекта: есть наша озвучка — расшифровываем её,
    нет — речь самого ролика. Второй случай возможен только с установленным
    распознавателем: что говорят в загруженном видео, мы заранее не знаем.
    """
    if not audio.get("subtitlesEnabled"):
        return None

    style = audio.get("subtitlesStyle") or "Крупные белые"

    if voice_path is not None:
        info = await ff.probe(voice_path)
        timings = await asyncio.to_thread(
            word_timings, voice_path, audio.get("voiceoverText") or "", info.duration
        )
        return build_ass(timings, workdir / "subtitles.ass", style)

    if not subtitles_available():
        logger.bind(module=MODULE).info(
            "Субтитры включены, но озвучки нет, а распознаватель речи не установлен "
            "(faster-whisper) — пропускаем"
        )
        return None

    info = await ff.probe(source_path)
    if not info.has_audio:
        logger.bind(module=MODULE).info(
            "Субтитры включены, но в ролике нет звуковой дорожки — пропускаем"
        )
        return None

    logger.bind(module=MODULE).info("Субтитры: расшифровываем речь из ролика")
    timings = await asyncio.to_thread(source_timings, source_path)
    return build_ass(timings, workdir / "subtitles.ass", style)


def _find_music(tag: str | None) -> Path | None:
    """Трек из фонотеки по тегу шаблона (ТЗ 2.1 п.5, 2.3)."""
    if not tag or tag == "none":
        return None

    folder = storage.path(f"{MUSIC_BUCKET}/{tag}")
    if not folder.is_dir():
        logger.bind(module=MODULE).info(
            f"Фонотека: нет папки {MUSIC_BUCKET}/{tag} — собираем без музыки"
        )
        return None

    tracks = sorted(p for p in folder.iterdir() if p.suffix.lower() in MUSIC_SUFFIXES)
    if not tracks:
        logger.bind(module=MODULE).info(
            f"Фонотека: в {MUSIC_BUCKET}/{tag} нет треков — собираем без музыки"
        )
        return None
    return tracks[0]


def _remap_overlays(structure: dict, fragments: list[Fragment]) -> list[Overlay]:
    """Надписи привязаны к сценам, а сцены после склейки сдвинулись на
    длительность переходов — переносим их на реальный таймлайн."""
    overlays = overlays_from_scenes(list(structure.get("scenes") or []))
    scenes = list(structure.get("scenes") or [])
    if not scenes or len(fragments) != len(scenes):
        return overlays

    by_start = {round(float(s.get("startSec", 0) or 0), 3): i for i, s in enumerate(scenes)}
    remapped: list[Overlay] = []
    for overlay in overlays:
        index = by_start.get(round(overlay.start, 3))
        if index is None or index >= len(fragments):
            remapped.append(overlay)
            continue
        fragment = fragments[index]
        remapped.append(
            Overlay(
                text=overlay.text,
                start=fragment.offset,
                end=fragment.offset + fragment.duration,
                position=overlay.position,
                style=overlay.style,
                animation=overlay.animation,
            )
        )
    return remapped


async def _render(
    *,
    merged: Path,
    fragments: list[Fragment],
    structure: dict,
    variables: dict[str, str] | None,
    target: Path,
    workdir: Path,
    voice_path: Path | None,
    music_path: Path | None,
    music_volume: float,
    subtitles_path: Path | None,
    duration: float,
    ducked_music_volume: float = 0.12,
    original_volume: float | None = None,
) -> None:
    """Финальный проход: надписи, субтитры, микрошум и сведение звука."""
    inputs = ["-i", str(merged)]
    next_index = 1
    music_index = voice_index = None

    if music_path is not None:
        # Короткий трек зациклим, лишнее обрежет -t.
        inputs += ["-stream_loop", "-1", "-i", str(music_path)]
        music_index = next_index
        next_index += 1
    if voice_path is not None:
        inputs += ["-i", str(voice_path)]
        voice_index = next_index
        next_index += 1

    overlays = _remap_overlays(structure, fragments)
    for overlay in overlays:
        overlay.text = templating.render(overlay.text, variables)
    video_chain = build_overlay_filters([o for o in overlays if o.text.strip()], workdir)
    if subtitles_path is not None:
        video_chain.append(f"ass='{ff.escape_path(subtitles_path)}'")
    video_chain.append(NOISE_FILTER)

    filter_parts = [f"[0:v]{','.join(video_chain)}[v]"]
    audio_label = _audio_graph(filter_parts, music_index, voice_index, music_volume, ducked_music_volume, original_volume)

    await ff.run(
        [
            ff.ffmpeg_bin(), *inputs,
            "-filter_complex", ";".join(filter_parts),
            "-map", "[v]",
            "-map", audio_label,
            *ff.ig_video_args(),
            *ff.ig_audio_args(),
            "-t", f"{duration:.3f}",
            "-movflags", "+faststart",
            "-y", str(target),
        ],
        timeout=1800,
        what="финальная сборка",
    )


def _audio_graph(
    filter_parts: list[str], music_index: int | None, voice_index: int | None, music_volume: float,
    ducked_music_volume: float = 0.12,
    original_volume: float | None = None,
) -> str:
    """Свести дорожки: озвучка поверх приглушённого оригинала плюс музыка.

    Когда озвучка есть, оригинальный звук уводим почти в ноль — иначе
    закадровый голос тонет в исходной дорожке.
    """
    sources: list[str] = []
    original_volume = (0.15 if voice_index is not None else 1.0) if original_volume is None else min(1, max(0, original_volume))
    filter_parts.append(f"[0:a]volume={original_volume}[a0]")
    sources.append("[a0]")

    if music_index is not None and voice_index is not None:
        ratio = min(20, max(1, music_volume / max(ducked_music_volume, 0.01)))
        filter_parts.append(f"[{voice_index}:a]asplit=2[duckkey][voicecopy]")
        filter_parts.append(f"[{music_index}:a]volume={max(music_volume, 0):.2f}[musicraw]")
        filter_parts.append(f"[musicraw][duckkey]sidechaincompress=threshold=0.03:ratio={ratio:.2f}:attack=20:release=300[amus]")
        filter_parts.append("[voicecopy]volume=1.6[avoc]")
        sources.extend(["[amus]", "[avoc]"])
    else:
        if music_index is not None:
            filter_parts.append(f"[{music_index}:a]volume={max(music_volume, 0):.2f}[amus]")
            sources.append("[amus]")
        if voice_index is not None:
            filter_parts.append(f"[{voice_index}:a]volume=1.6[avoc]")
            sources.append("[avoc]")

    if len(sources) == 1:
        return "[a0]"

    filter_parts.append(
        f"{''.join(sources)}amix=inputs={len(sources)}:duration=first:"
        f"dropout_transition=0:normalize=0[a]"
    )
    return "[a]"


async def _validate(target: Path, workdir: Path) -> None:
    """Проверить результат и, если надо, перекодировать (ТЗ 2.1).

    Валидный файл не трогаем: лишний проход только теряет чёткость.
    """
    info = await ff.probe(target)
    problems = ff.validate_for_instagram(info)
    if not problems:
        logger.bind(module=MODULE).info(
            f"Монтаж: {info.resolution}, {info.duration:.1f}с, {info.size_mb:.1f} МБ — "
            f"готово к публикации"
        )
        return

    # Слишком короткое или длинное перекодированием не лечится — сообщаем.
    blocking = [p for p in problems if "длительность" in p]
    if blocking:
        logger.bind(module=MODULE).warning(f"Монтаж: {'; '.join(problems)}")
        return

    logger.bind(module=MODULE).warning(
        f"Монтаж: результат не проходит проверку ({'; '.join(problems)}) — перекодируем"
    )
    fixed = await ff.fix_for_instagram(target, workdir / "fixed.mp4")
    shutil.move(str(fixed), str(target))
