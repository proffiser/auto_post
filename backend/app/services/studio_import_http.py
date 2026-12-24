"""Bounded direct-media HTTP downloads with DNS-pinned SSRF protection."""

import http.client
import ipaddress
import shutil
import socket
import ssl
import threading
import time
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

from app.core.config import settings
from app.services.storage import safe_filename

CHUNK = 1024 * 1024
FREE_SPACE_RESERVE = 1024 * 1024 * 1024
REDIRECTS = {301, 302, 303, 307, 308}
SUFFIX_FAMILY = {
    ".mp4": "video", ".mov": "video", ".avi": "video", ".webm": "video",
    ".jpg": "image", ".jpeg": "image", ".png": "image", ".webp": "image",
    ".mp3": "audio", ".wav": "audio",
}
MIME_SUFFIX = {
    "video/mp4": ".mp4", "video/quicktime": ".mov", "video/x-msvideo": ".avi", "video/webm": ".webm",
    "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
    "audio/mpeg": ".mp3", "audio/mp3": ".mp3", "audio/wav": ".wav", "audio/x-wav": ".wav",
}


class ImportDownloadError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class _PinnedHTTP(http.client.HTTPConnection):
    def __init__(self, host: str, port: int, address: str):
        super().__init__(host, port, timeout=settings.import_connect_timeout_sec)
        self.address = address

    def connect(self) -> None:
        self.sock = socket.create_connection((self.address, self.port), timeout=self.timeout)
        self.sock.settimeout(settings.import_read_timeout_sec)


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host: str, port: int, address: str):
        super().__init__(host, port, timeout=settings.import_connect_timeout_sec,
                         context=ssl.create_default_context())
        self.address = address

    def connect(self) -> None:
        sock = socket.create_connection((self.address, self.port), timeout=self.timeout)
        sock.settimeout(settings.import_read_timeout_sec)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _public_address(host: str, port: int) -> str:
    try:
        resolved = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addresses = {item[4][0] for item in resolved}
    except (OSError, ValueError) as exc:
        raise ImportDownloadError("DNS_FAILED", "Не удалось найти адрес источника") from exc
    if not addresses or any(not ipaddress.ip_address(value).is_global for value in addresses):
        raise ImportDownloadError("PRIVATE_ADDRESS", "Внутренние адреса нельзя использовать для импорта")
    return sorted(addresses, key=lambda value: (":" in value, value))[0]


def _target(url: str) -> tuple[str, str, int, str, str]:
    if len(url) > 4096:
        raise ImportDownloadError("INVALID_URL", "Ссылка слишком длинная")
    try:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        host = parts.hostname
        port = parts.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise ImportDownloadError("INVALID_URL", "Проверьте ссылку") from exc
    if scheme not in {"http", "https"} or not host or parts.username or parts.password or parts.fragment:
        raise ImportDownloadError("INVALID_URL", "Нужна прямая HTTP/HTTPS-ссылка без логина и фрагмента")
    normalized_host = host.rstrip(".").lower()
    if normalized_host in {"youtube.com", "youtu.be", "youtube-nocookie.com"} or any(
        normalized_host.endswith("." + domain)
        for domain in ("youtube.com", "youtu.be", "youtube-nocookie.com")
    ):
        raise ImportDownloadError(
            "YOUTUBE_LINK_UNSUPPORTED",
            "Ссылка YouTube ведёт на страницу, а не на файл. Для своего ролика загрузите файл из YouTube Studio "
            "или укажите прямую ссылку на исходный файл в облаке.",
        )
    address = _public_address(host, port)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    return scheme, host, port, path, address


def open_media(url: str, method: str = "GET") -> tuple[http.client.HTTPConnection, http.client.HTTPResponse, str]:
    current = url
    for _ in range(settings.import_max_redirects + 1):
        scheme, host, port, path, address = _target(current)
        conn = _PinnedHTTPS(host, port, address) if scheme == "https" else _PinnedHTTP(host, port, address)
        try:
            conn.request(method, path, headers={"User-Agent": "AutoPost-Studio/1.0", "Accept-Encoding": "identity"})
            response = conn.getresponse()
            if response.status in REDIRECTS:
                destination = response.getheader("Location")
                conn.close()
                if not destination:
                    raise ImportDownloadError("INVALID_REDIRECT", "Источник вернул пустое перенаправление")
                current = urljoin(current, destination)
                continue
            if method == "HEAD" and response.status in {405, 501}:
                return conn, response, current
            if response.status != 200:
                conn.close()
                raise ImportDownloadError("SOURCE_UNAVAILABLE", f"Источник вернул HTTP {response.status}")
            return conn, response, current
        except BaseException:
            conn.close()
            raise
    raise ImportDownloadError("TOO_MANY_REDIRECTS", "Слишком много перенаправлений")


def _media_name(final_url: str, content_type: str, disposition: str | None) -> tuple[str, str]:
    import re

    name = ""
    if disposition:
        match = re.search(r"filename\*?=(?:UTF-8''|\")?([^\";]+)", disposition, re.IGNORECASE)
        if match:
            name = unquote(match.group(1).strip().strip('"'))
    if not name:
        name = unquote(urlsplit(final_url).path.rsplit("/", 1)[-1])
    name = safe_filename(name.replace("\\", "/").rsplit("/", 1)[-1])
    suffix = Path(name).suffix.lower()
    media_type = content_type.partition(";")[0].strip().lower()
    if suffix and suffix not in SUFFIX_FAMILY:
        raise ImportDownloadError("UNSUPPORTED_LINK", "Этот тип ссылки пока не поддерживается")
    if media_type in {"text/html", "application/xhtml+xml", "application/json"}:
        raise ImportDownloadError("UNSUPPORTED_LINK", "Этот тип ссылки пока не поддерживается")
    if media_type in MIME_SUFFIX and suffix and SUFFIX_FAMILY[suffix] != SUFFIX_FAMILY[MIME_SUFFIX[media_type]]:
        raise ImportDownloadError("INVALID_MEDIA", "Тип файла не совпадает с ответом сервера")
    if not suffix:
        suffix = MIME_SUFFIX.get(media_type, "")
        if not suffix:
            raise ImportDownloadError("UNSUPPORTED_LINK", "Нужна прямая ссылка на медиафайл")
        name = name + suffix
    return name[:255], SUFFIX_FAMILY[suffix]


def _content_size(response: http.client.HTTPResponse) -> int | None:
    raw = response.getheader("Content-Length")
    try:
        size = int(raw) if raw is not None else None
    except ValueError:
        size = None
    if size is not None and size < 0:
        size = None
    if size is not None and size > settings.max_import_mb * 1024 * 1024:
        raise ImportDownloadError("FILE_TOO_LARGE", f"Файл больше {settings.max_import_mb} МБ")
    return size


def _metadata(response: http.client.HTTPResponse, final_url: str) -> dict:
    encoding = (response.getheader("Content-Encoding") or "identity").lower()
    if encoding != "identity":
        raise ImportDownloadError("UNSUPPORTED_ENCODING", "Источник вернул сжатый HTTP-поток")
    content_type = response.getheader("Content-Type") or "application/octet-stream"
    name, family = _media_name(final_url, content_type, response.getheader("Content-Disposition"))
    return {"filename": name, "family": family, "contentType": content_type,
            "bytesTotal": _content_size(response), "host": urlsplit(final_url).hostname}


def inspect_url(url: str) -> dict:
    try:
        conn, response, final_url = open_media(url, "HEAD")
        if response.status in {405, 501}:
            conn.close()
            conn, response, final_url = open_media(url, "GET")
        try:
            return _metadata(response, final_url)
        finally:
            conn.close()
    except (OSError, TimeoutError, ssl.SSLError, http.client.HTTPException) as exc:
        raise ImportDownloadError("SOURCE_UNAVAILABLE", "Не удалось подключиться к источнику") from exc


def download_url(url: str, target: Path, cancelled: threading.Event, on_progress) -> dict:
    """The caller owns target cleanup. Each redirect performs new DNS validation."""
    started = time.monotonic()
    try:
        conn, response, final_url = open_media(url, "GET")
        try:
            meta = _metadata(response, final_url)
            total = meta["bytesTotal"]
            downloaded = 0
            limit = settings.max_import_mb * 1024 * 1024
            target.parent.mkdir(parents=True, exist_ok=True)
            if total is not None and shutil.disk_usage(target.parent).free < total + FREE_SPACE_RESERVE:
                raise ImportDownloadError("NO_SPACE", "Недостаточно свободного места для импорта")
            with target.open("wb") as output:
                while True:
                    if cancelled.is_set():
                        raise ImportDownloadError("CANCELLED", "Импорт отменён")
                    if time.monotonic() - started > settings.import_max_duration_sec:
                        raise ImportDownloadError("DOWNLOAD_TIMEOUT", "Превышено время импорта")
                    chunk = response.read(CHUNK)
                    if not chunk:
                        break
                    downloaded += len(chunk)
                    if downloaded > limit:
                        raise ImportDownloadError("FILE_TOO_LARGE", f"Файл больше {settings.max_import_mb} МБ")
                    if shutil.disk_usage(target.parent).free < len(chunk) + FREE_SPACE_RESERVE:
                        raise ImportDownloadError("NO_SPACE", "Недостаточно свободного места для импорта")
                    output.write(chunk)
                    on_progress(downloaded, total)
            if not downloaded or (total is not None and downloaded != total):
                raise ImportDownloadError("INCOMPLETE_DOWNLOAD", "Источник передал файл не полностью")
            return {**meta, "bytesDownloaded": downloaded}
        finally:
            conn.close()
    except (OSError, TimeoutError, ssl.SSLError, http.client.HTTPException) as exc:
        raise ImportDownloadError("DOWNLOAD_FAILED", "Скачивание прервано источником") from exc
