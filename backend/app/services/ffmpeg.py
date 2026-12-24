"""Обвязка ffmpeg: поиск бинарника, параметры Instagram Reels, запуск, probe,
валидация и авто-фикс.

Перенос `tg_bot/services/video_composer.py` из insta_auto_men (ТЗ 0.1, 2.1).
Что изменилось: вместо готовой сборки «видео + озвучка» здесь остались только
кирпичи (аргументы, нормализация, probe, валидация) — саму сборку по шаблону
делает `composer.py`, а логирование переехало на loguru.
"""

import asyncio
import json
import os
import shutil
import subprocess
import tempfile
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger

# Целевые параметры Instagram Reels. Меняются здесь — один источник правды.
IG_WIDTH = 1080
IG_HEIGHT = 1920
IG_FPS = 30
IG_VIDEO_BITRATE = "4000k"
IG_VIDEO_MAXRATE = "5000k"
IG_VIDEO_BUFSIZE = "8000k"
IG_VIDEO_CRF = "18"
# Пресет x264 вынесен в окружение: боевое значение slow даёт лучшую картинку
# на том же битрейте, но для тестов и отладки нужен быстрый прогон.
IG_VIDEO_PRESET = os.getenv("FFMPEG_PRESET", "slow")
IG_VIDEO_PROFILE = "high"
IG_VIDEO_LEVEL = "4.0"
IG_AUDIO_BITRATE = "192k"
IG_AUDIO_RATE = "44100"

IG_MIN_DURATION = 3.0
IG_MAX_DURATION = 90.0
IG_MAX_SIZE_MB = 250

MODULE = "video_processing"

# Scoped to the render task: a fast preview must not change concurrent final jobs.
_preview_encoding: ContextVar[bool] = ContextVar("preview_encoding", default=False)
_stage_progress: ContextVar[tuple | None] = ContextVar("ffmpeg_stage_progress", default=None)


@contextmanager
def encoding_profile(preview: bool = False):
    token = _preview_encoding.set(preview)
    try:
        yield
    finally:
        _preview_encoding.reset(token)


@contextmanager
def progress_tracking(callback, duration: float):
    token = _stage_progress.set((callback, max(duration, 0.01)))
    try:
        yield
    finally:
        _stage_progress.reset(token)


class FfmpegError(RuntimeError):
    """Ненулевой код возврата ffmpeg. В сообщении — хвост stderr."""


def ffmpeg_bin(name: str = "ffmpeg") -> str:
    """Найти ffmpeg/ffprobe: PATH → winget → переменная FFMPEG_PATH."""
    found = shutil.which(name)
    if found:
        return found

    winget_dir = Path.home() / "AppData/Local/Microsoft/WinGet/Packages"
    for directory in winget_dir.glob("Gyan.FFmpeg*/ffmpeg-*/bin"):
        candidate = directory / f"{name}.exe"
        if candidate.exists():
            return str(candidate)

    env_path = os.getenv("FFMPEG_PATH", "")
    if env_path:
        for candidate in (Path(env_path) / f"{name}.exe", Path(env_path) / name):
            if candidate.exists():
                return str(candidate)

    return name


def ffmpeg_available() -> bool:
    return shutil.which(ffmpeg_bin()) is not None or Path(ffmpeg_bin()).exists()


def ig_video_args() -> list[str]:
    preview = _preview_encoding.get()
    return [
        "-c:v", "libx264",
        "-profile:v", IG_VIDEO_PROFILE,
        "-level:v", IG_VIDEO_LEVEL,
        "-pix_fmt", "yuv420p",
        "-b:v", "1800k" if preview else IG_VIDEO_BITRATE,
        "-maxrate", "2500k" if preview else IG_VIDEO_MAXRATE,
        "-bufsize", "5000k" if preview else IG_VIDEO_BUFSIZE,
        "-crf", "23" if preview else IG_VIDEO_CRF,
        "-preset", "ultrafast" if preview else IG_VIDEO_PRESET,
        "-r", str(IG_FPS),
    ]


def ig_audio_args() -> list[str]:
    return ["-c:a", "aac", "-b:a", IG_AUDIO_BITRATE, "-ar", IG_AUDIO_RATE]


def normalize_filter(fps: int = IG_FPS, *, fit_mode: str = "contain", crop_x: float = 0.5,
                     full_frame_background: bool = False) -> str:
    """Приведение любого клипа к общему знаменателю перед склейкой.

    Без `fps=` + `setpts=PTS-STARTPTS` + `-fps_mode cfr` источники с
    переменным фреймрейтом ускоряются при concat через demuxer — это было
    отдельно вылечено в insta_auto_men, повторяем ту же цепочку.
    """
    if fit_mode not in {"contain", "cover"}:
        raise ValueError("Unsupported video fit mode")
    if not 0 <= crop_x <= 1:
        raise ValueError("Unsupported crop position")
    if full_frame_background and fit_mode=='contain':
        return (
            f'split=2[context_bg][context_fg];[context_bg]scale={IG_WIDTH}:{IG_HEIGHT}:force_original_aspect_ratio=increase,'
            f'crop={IG_WIDTH}:{IG_HEIGHT},boxblur=20:1[context_backdrop];'
            f'[context_fg]scale={IG_WIDTH}:{IG_HEIGHT}:force_original_aspect_ratio=decrease[context_foreground];'
            f'[context_backdrop][context_foreground]overlay=(W-w)/2:(H-h)/2:shortest=1,'
            f'setsar=1,fps={fps},format=yuv420p,setpts=PTS-STARTPTS'
        )
    sizing = (
        f"scale={IG_WIDTH}:{IG_HEIGHT}:force_original_aspect_ratio=increase,"
        f"crop={IG_WIDTH}:{IG_HEIGHT}:(in_w-out_w)*{crop_x:.4f}:(in_h-out_h)/2"
        if fit_mode == "cover" else
        f"scale={IG_WIDTH}:{IG_HEIGHT}:force_original_aspect_ratio=decrease,"
        f"pad={IG_WIDTH}:{IG_HEIGHT}:(ow-iw)/2:(oh-ih)/2"
    )
    return (
        f"{sizing},"
        "setsar=1,"
        f"fps={fps},"
        "format=yuv420p,"
        "setpts=PTS-STARTPTS"
    )


def escape_path(path: Path | str) -> str:
    """Путь внутри значения фильтра: слеши вперёд, двоеточие экранировано.

    Нужно для `ass=`, `textfile=` и прочих фильтров, где Windows-путь
    `C:\\...` иначе разбирается как разделитель параметров.
    """
    return str(path).replace("\\", "/").replace(":", "\\:")


async def _exec(
    cmd: list[str], timeout: float, what: str, binary: bool
) -> subprocess.CompletedProcess:
    """Запустить ffmpeg и вернуть завершённый процесс.

    `binary` включается там, где нужен сырой stdout: замер ширины текста
    получает от ffmpeg не сообщения, а пиксели.
    """
    logger.bind(module=MODULE).debug(f"{what}: {' '.join(cmd[:6])} … ({len(cmd)} арг.)")
    kwargs: dict[str, Any] = {"capture_output": True, "timeout": timeout}
    if not binary:
        kwargs |= {"text": True, "encoding": "utf-8", "errors": "replace"}

    try:
        result = await asyncio.to_thread(subprocess.run, cmd, **kwargs)
    except subprocess.TimeoutExpired as e:
        raise FfmpegError(f"{what}: превышено время ожидания ({timeout:.0f}с)") from e
    except FileNotFoundError as e:
        raise FfmpegError(
            "ffmpeg не найден. Установите его (winget install Gyan.FFmpeg) "
            "или укажите путь в FFMPEG_PATH"
        ) from e

    if result.returncode != 0:
        stderr = result.stderr
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", "replace")
        tail = (stderr or "").strip().splitlines()[-6:]
        raise FfmpegError(
            f"{what}: {' | '.join(tail) or 'код возврата ' + str(result.returncode)}"
        )
    return result


async def run(cmd: list[str], timeout: float = 300, what: str = "ffmpeg") -> str:
    """Запустить ffmpeg и вернуть stderr (там он пишет прогресс и ошибки)."""
    tracking = _stage_progress.get()
    if tracking is None:
        result = await _exec(cmd, timeout, what, binary=False)
        return result.stderr or ""
    callback, duration = tracking
    with tempfile.NamedTemporaryFile(prefix="ffmpeg-progress-", suffix=".txt", delete=False) as handle:
        progress_file = Path(handle.name)
    command = [cmd[0], "-progress", str(progress_file), "-stats_period", "1", "-nostats", *cmd[1:]]
    process = asyncio.create_task(_exec(command, timeout, what, binary=False))
    last = -1.0
    try:
        while True:
            await asyncio.wait({process}, timeout=1)
            data = progress_file.read_text(encoding="utf-8", errors="replace")
            times = [line.partition("=")[2] for line in data.splitlines() if line.startswith("out_time_us=")]
            if times and times[-1].lstrip("-").isdigit():
                value = max(0.0, min(1.0, int(times[-1]) / 1_000_000 / duration))
                if value > last:
                    await callback(value)
                    last = value
            if process.done():
                break
        result = await process
        await callback(1.0)
    finally:
        if not process.done():
            process.cancel()
        with suppress(OSError):
            progress_file.unlink(missing_ok=True)
    return result.stderr or ""


async def run_capture(cmd: list[str], timeout: float = 300, what: str = "ffmpeg") -> bytes:
    """Запустить ffmpeg и вернуть сырой stdout.

    Отдельно от `run`, а не флагом: у них разный тип результата, и вызывающий
    код не должен гадать, что ему вернули. Пользуется этим только замер
    ширины текста — он читает пиксели из трубы, а не файл с диска.
    """
    result = await _exec(cmd, timeout, what, binary=True)
    return result.stdout or b""


@dataclass(slots=True)
class MediaInfo:
    duration: float = 0.0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    video_codec: str = ""
    audio_codec: str = ""
    size_mb: float = 0.0
    container: str = ""
    rotation: int = 0
    video_streams: int = 0
    audio_streams: int = 0
    video_duration: float = 0.0

    @property
    def has_video(self) -> bool:
        return bool(self.video_codec)

    @property
    def has_audio(self) -> bool:
        return bool(self.audio_codec)

    @property
    def resolution(self) -> str:
        return f"{self.width}x{self.height}"


async def probe(path: Path | str) -> MediaInfo:
    """Параметры файла через ffprobe. На нечитаемом файле — пустой MediaInfo."""
    cmd = [
        ffmpeg_bin("ffprobe"),
        "-v", "quiet",
        "-print_format", "json",
        "-show_streams",
        "-show_format",
        str(path),
    ]
    try:
        result = await asyncio.to_thread(
            subprocess.run, cmd, capture_output=True, text=True, timeout=60,
            encoding="utf-8", errors="replace",
        )
        info: dict[str, Any] = json.loads(result.stdout or "{}")
    except (subprocess.SubprocessError, FileNotFoundError, ValueError) as e:
        logger.bind(module=MODULE).warning(f"ffprobe не смог прочитать {path}: {e}")
        return MediaInfo()

    media = MediaInfo()
    for stream in info.get("streams", []):
        if stream.get("codec_type") == "video":
            media.video_streams += 1
        elif stream.get("codec_type") == "audio":
            media.audio_streams += 1
        if stream.get("codec_type") == "video" and not media.video_codec:
            media.video_codec = stream.get("codec_name", "")
            media.width = int(stream.get("width") or 0)
            media.height = int(stream.get("height") or 0)
            media.fps = _parse_fps(stream.get("r_frame_rate", "0/1"))
            try:
                media.video_duration = float(stream.get("duration") or 0)
            except (ValueError, TypeError):
                media.video_duration = 0.0
            for side_data in stream.get("side_data_list") or []:
                if "rotation" in side_data:
                    media.rotation = int(side_data["rotation"])
                    break
            if not media.rotation:
                media.rotation = int((stream.get("tags") or {}).get("rotate") or 0)
        elif stream.get("codec_type") == "audio" and not media.audio_codec:
            media.audio_codec = stream.get("codec_name", "")

    fmt = info.get("format", {}) or {}
    media.container = str(fmt.get("format_name") or "")
    media.duration = float(fmt.get("duration") or 0)
    media.size_mb = round(int(fmt.get("size") or 0) / (1024 * 1024), 2)
    return media


def _parse_fps(value: str) -> float:
    try:
        num, den = (float(x) for x in value.split("/"))
        return round(num / den, 2) if den else 0.0
    except (ValueError, ZeroDivisionError):
        return 0.0


def validate_for_instagram(media: MediaInfo) -> list[str]:
    """Список претензий к файлу. Пустой список — файл готов к публикации.

    Перекодировать валидный файл нельзя: каждый лишний проход теряет
    чёткость, ради этого проверка и существует.
    """
    problems: list[str] = []

    if not media.has_video:
        problems.append("нет видео-потока")
        return problems

    if media.video_codec != "h264":
        problems.append(f"кодек {media.video_codec or '?'} вместо h264")
    if (media.width, media.height) != (IG_WIDTH, IG_HEIGHT):
        problems.append(f"разрешение {media.resolution} вместо {IG_WIDTH}x{IG_HEIGHT}")
    if media.fps and not (23 <= media.fps <= 31):
        problems.append(f"частота кадров {media.fps} вместо {IG_FPS}")
    if media.has_audio and media.audio_codec != "aac":
        problems.append(f"аудио {media.audio_codec} вместо aac")
    if media.duration and media.duration < IG_MIN_DURATION:
        problems.append(f"длительность {media.duration:.1f}с меньше {IG_MIN_DURATION:.0f}с")
    if media.duration > IG_MAX_DURATION:
        problems.append(f"длительность {media.duration:.1f}с больше {IG_MAX_DURATION:.0f}с")
    if media.size_mb > IG_MAX_SIZE_MB:
        problems.append(f"размер {media.size_mb:.0f} МБ больше {IG_MAX_SIZE_MB} МБ")

    return problems


# --- TikTok ---------------------------------------------------------------

# Пределы TikTok на 06.09.2026. Длительность сюда не входит намеренно: она
# зависит от аккаунта, и предельное значение должен передавать вызывающий код.
TIKTOK_MAX_SIZE_MB = 4 * 1024
TIKTOK_MIN_DURATION = 3.0


def has_faststart(path: Path) -> bool:
    """Лежит ли `moov` перед `mdat`.

    Без этого проигрыватель обязан скачать файл целиком, прежде чем показать
    первый кадр. Площадки такое либо отвергают, либо перекодируют сами, теряя
    качество. `+faststart` в наших проходах это обеспечивает, но файл мог
    прийти и со стороны — проверяем по факту.

    Читаем начало файла, а не весь: атом `moov` в правильном файле стоит в
    первых килобайтах, и если его там нет, дальше искать незачем.
    """
    try:
        with path.open("rb") as файл:
            голова = файл.read(1024 * 1024)
    except OSError:
        return False

    moov = голова.find(b"moov")
    mdat = голова.find(b"mdat")
    if moov == -1:
        # `moov` не в первом мегабайте — значит он в конце файла.
        return False
    return mdat == -1 or moov < mdat


def validate_for_tiktok(
    media: MediaInfo, path: Path | None = None, max_duration_sec: float = 0
) -> list[str]:
    """Список претензий к файлу для TikTok. Пустой список — можно отправлять.

    Проверяем до отправки осознанно: загрузка ролика идёт минутами, и узнавать
    об отказе после неё — терять время впустую. Заодно пользователь получает
    внятную причину сразу, а не «что-то пошло не так» от площадки.
    """
    problems: list[str] = []

    if not media.has_video:
        problems.append("в файле нет видео-дорожки — площадка принимает только видео")
        return problems

    if media.video_codec != "h264":
        problems.append(f"кодек {media.video_codec or '?'} вместо h264")
    if media.width and media.height and media.height <= media.width:
        problems.append(
            f"горизонтальный кадр {media.resolution} — нужен вертикальный 9:16"
        )
    if max_duration_sec and media.duration > max_duration_sec:
        problems.append(
            f"длительность {media.duration:.0f}с больше разрешённых аккаунту "
            f"{max_duration_sec:.0f}с"
        )
    if media.duration and media.duration < TIKTOK_MIN_DURATION:
        problems.append(f"длительность {media.duration:.1f}с меньше {TIKTOK_MIN_DURATION:.0f}с")
    if media.size_mb > TIKTOK_MAX_SIZE_MB:
        problems.append(f"размер {media.size_mb:.0f} МБ больше {TIKTOK_MAX_SIZE_MB} МБ")
    if path is not None and not has_faststart(path):
        problems.append("moov не в начале файла — ролик не начнёт играть до полной загрузки")

    return problems


async def fix_for_instagram(source: Path, target: Path, timeout: float = 600) -> Path:
    """Перекодировать в формат Reels. Вызывается только когда валидация
    нашла проблемы."""
    target.parent.mkdir(parents=True, exist_ok=True)
    await run(
        [
            ffmpeg_bin(),
            "-i", str(source),
            "-vf", normalize_filter(),
            *ig_video_args(),
            *ig_audio_args(),
            "-movflags", "+faststart",
            "-y", str(target),
        ],
        timeout=timeout,
        what="ig-fix",
    )
    return target
