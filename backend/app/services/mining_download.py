"""Download a canonical YouTube candidate into Studio's bounded import pipeline."""

import shutil
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit
from pydantic import SecretStr

from app.core.config import settings
from app.services.creative_mining_provider import youtube_id_from_url
from app.services.ffmpeg import ffmpeg_bin
from app.services.studio_import_http import ImportDownloadError, FREE_SPACE_RESERVE

# H.264/30fps is cheap to decode on the CPU workers. A 26-minute AV1/60fps
# source can exhaust the validation budget before any creative analysis starts.
# Bound both dimensions so portrait 720x1280/1080x1920 is not reduced to 480p.
YOUTUBE_SOURCE_FORMAT = (
    "bv[width<=?1920][height<=1920][fps<=30][vcodec^=avc1][ext=mp4]+ba[ext=m4a]/"
    "b[width<=?1920][height<=1920][fps<=30][vcodec^=avc1][ext=mp4]/"
    "bv[width<=?1920][height<=1920][vcodec^=avc1][ext=mp4]+ba[ext=m4a]/"
    "bv*[width<=?1920][height<=1920][ext=mp4]+ba[ext=m4a]/b[width<=?1920][height<=1920][ext=mp4]/b[width<=?1920][height<=1920]"
)

# A muted render must not require acquiring the original audio first. Every
# alternative is video-only; there is deliberately no merged/audio fallback.
# An explicit acodec check also excludes formats whose audio codec is unknown.
YOUTUBE_VIDEO_ONLY_FORMAT = (
    "bv[acodec=none][width<=?1920][height<=1920][fps<=30][vcodec^=avc1][ext=mp4]/"
    "bv[acodec=none][width<=?1920][height<=1920][vcodec^=avc1][ext=mp4]/"
    "bv[acodec=none][width<=?1920][height<=1920][ext=mp4]/"
    "bv[acodec=none][width<=?1920][height<=1920]"
)


def _is_video_only_format(info: dict) -> bool:
    """Require explicit audio absence before yt-dlp can select or probe media."""
    if not isinstance(info, dict):
        return False
    video_codec = info.get("vcodec")
    return (
        info.get("acodec") == "none"
        and isinstance(video_codec, str)
        and video_codec not in {"", "none", "unknown"}
        and not info.get("has_drm")
        and not info.get("requested_formats")
    )


class _QuietLogger:
    def debug(self, _message): pass
    def warning(self, _message): pass
    def error(self, _message): pass


def _source_proxy(configured: SecretStr | None = None) -> SecretStr | None:
    """Dedicated backend egress, never a phone/account proxy selection."""
    value=(configured if configured is not None else settings.youtube_source_proxy_url).get_secret_value().strip()
    if not value:return None
    try:
        parts=urlsplit(value)
        valid=(parts.scheme in {'http','https','socks5','socks5h'} and bool(parts.hostname)
            and (parts.port is None or 1<=parts.port<=65535) and parts.path in {'','/'}
            and not parts.query and not parts.fragment and not any(c.isspace() for c in value))
    except ValueError:valid=False
    if not valid:
        raise ImportDownloadError('SOURCE_PROXY_INVALID','Подключение для получения исходников настроено неверно. Проверьте настройки сервера') from None
    return SecretStr(value)


def download_youtube(url: str, target: Path, cancelled: threading.Event, on_progress, *,
                     connection=None, video_only: bool = False) -> dict:
    from yt_dlp import YoutubeDL
    from yt_dlp.utils import DownloadError

    video_id = youtube_id_from_url(url)
    source_proxy=_source_proxy(connection.proxy if connection is not None else None)
    target.parent.mkdir(parents=True, exist_ok=True)
    limit = min(settings.max_import_mb, settings.max_upload_mb) * 1024 * 1024
    if shutil.disk_usage(target.parent).free < limit + FREE_SPACE_RESERVE:
        raise ImportDownloadError("INSUFFICIENT_SPACE", "Недостаточно места для загрузки видео")
    started = time.monotonic()

    def check():
        if cancelled.is_set():
            raise ImportDownloadError("CANCELLED", "Загрузка отменена")
        if time.monotonic() - started > 300:
            raise ImportDownloadError("DOWNLOAD_TIMEOUT", "Загрузка заняла слишком много времени. Повторите попытку")

    def progress(data):
        check()
        downloaded = data.get("downloaded_bytes") or 0
        total = data.get("total_bytes") or data.get("total_bytes_estimate")
        if downloaded > limit or (total and total > limit):
            raise ImportDownloadError("FILE_TOO_LARGE", "Видео превышает лимит размера")
        on_progress(downloaded, total)

    def validate(info, *, incomplete=False):
        check()
        if info.get("is_live") or info.get("live_status") == "is_upcoming":
            raise ImportDownloadError("LIVE_UNSUPPORTED", "Выберите завершённое видео вместо трансляции")
        if (info.get("duration") or 0) > settings.import_max_duration_sec:
            raise ImportDownloadError("VIDEO_TOO_LONG", "Видео превышает лимит длительности")
        if video_only:
            formats = info.get("formats")
            if formats is not None:
                # This callback runs before format selection. Remove unsafe or
                # ambiguous entries before yt-dlp can test their media URLs.
                info["formats"] = [item for item in formats if _is_video_only_format(item)]
                available = bool(info["formats"])
            else:
                # Initial metadata can be incomplete. The selected full entry
                # must still explicitly identify a separate video stream.
                available = bool(incomplete) or _is_video_only_format(info)
            if not available:
                raise ImportDownloadError("YOUTUBE_VIDEO_ONLY_UNAVAILABLE",
                    "У этого источника нет доступного отдельного видеопотока без аудио")
        return None

    with tempfile.TemporaryDirectory(prefix="youtube-", dir=target.parent) as directory:
        options = {
            "format": YOUTUBE_VIDEO_ONLY_FORMAT if video_only else YOUTUBE_SOURCE_FORMAT,
            "outtmpl": str(Path(directory) / "video.%(ext)s"),
            "merge_output_format": "mp4", "noplaylist": True,
            "socket_timeout": 15, "retries": 2, "fragment_retries": 2,
            "max_filesize": limit, "progress_hooks": [progress], "match_filter": validate,
            "ffmpeg_location": str(Path(ffmpeg_bin()).parent),
            "js_runtimes": {"node": {}}, "cachedir": False,
            "quiet": True, "no_warnings": True, "logger": _QuietLogger(),
        }
        if video_only:
            # Do not let format availability checks fetch an unselected stream.
            options["check_formats"] = False
        if source_proxy:options['proxy']=source_proxy.get_secret_value()
        if connection is not None:
            options['cookiesfrombrowser']=('chrome',str(connection.browser_profile),None,None)
            # Keep source imports from monopolising a shared network connection.
            options['ratelimit']=1024*1024
        try:
            with YoutubeDL(options) as downloader:
                info = downloader.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=True)
        except DownloadError as exc:
            message = str(exc).lower()
            if connection is not None and any(marker in message for marker in (
                'cookies are no longer valid','cookies have been rotated','failed to decrypt',
                'could not copy chrome cookie','failed to load cookies')):
                raise ImportDownloadError('YOUTUBE_SOURCE_SESSION_EXPIRED',
                    'Сеанс YouTube для получения исходников истёк. Выполните повторный вход') from None
            if source_proxy and any(marker in message for marker in ('407','proxy authentication','proxy connection','connect to proxy','tunnel connection failed')):
                raise ImportDownloadError('SOURCE_PROXY_UNAVAILABLE',
                    'Подключение для получения исходников недоступно. Проверьте настройки сервера') from None
            if 'not a bot' in message or "you're a bot" in message:
                raise ImportDownloadError('YOUTUBE_PROVIDER_CHALLENGE',
                    'YouTube временно ограничил автоматическое получение файлов. Попробуем позже или возьмём доступный исходник') from None
            if "sign in" in message or "confirm your age" in message or "private video" in message:
                raise ImportDownloadError("YOUTUBE_AUTH_REQUIRED", "YouTube требует авторизацию для этого видео") from None
            if video_only and any(marker in message for marker in (
                    'requested format is not available', 'no suitable formats', 'only images are available')):
                raise ImportDownloadError("YOUTUBE_VIDEO_ONLY_UNAVAILABLE",
                    "У этого источника нет доступного отдельного видеопотока без аудио") from None
            raise ImportDownloadError("YOUTUBE_DOWNLOAD_FAILED", "Не удалось скачать видео с YouTube. Повторите попытку или выберите другой ролик") from None
        except ImportDownloadError:raise
        except Exception:
            if source_proxy:
                raise ImportDownloadError('SOURCE_PROXY_UNAVAILABLE',
                    'Не удалось получить исходник через подключение сервера') from None
            raise
        finally:
            # Keep credentials out of later exception diagnostics/locals.
            options.pop('proxy',None)
            options.pop('cookiesfrombrowser',None)
        check()
        files = [path for path in Path(directory).glob("video.*") if path.suffix in {".mp4", ".webm", ".mkv"}]
        if not info or len(files) != 1 or not files[0].stat().st_size:
            raise ImportDownloadError("YOUTUBE_DOWNLOAD_FAILED", "YouTube не вернул видеофайл")
        source = files[0]
        size = source.stat().st_size
        if size > limit:
            raise ImportDownloadError("FILE_TOO_LARGE", "Видео превышает лимит размера")
        suffix = source.suffix
        source.replace(target)
        return {"filename": f"youtube-{video_id}{suffix}", "family": "video", "bytesDownloaded": size,
                "bytesTotal": size, "host": "www.youtube.com", "contentType": "video/mp4" if suffix == ".mp4" else "video/webm"}
