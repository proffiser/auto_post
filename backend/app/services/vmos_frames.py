"""Fresh, one-use phone frames sent through the ADB API and our HTTPS origin.

Only a pending nonce authorizes an upload. Images and bearer headers are never
logged, shared between requests or retained after the capture finishes.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import hmac
from io import BytesIO
import json
from pathlib import Path
import re
import secrets
import shlex
import time
from urllib.parse import urlsplit

from PIL import Image, UnidentifiedImageError

from app.core.config import settings
from app.services.storage import storage

MAX_FRAME_BYTES = 5 * 1024 * 1024
FRAME_TTL = 60
_NONCE = re.compile(r"[0-9a-f]{32}")


def root() -> Path:
    directory = storage.path("vmos/frame-callbacks")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    return directory


def signature(nonce: str, expires: int) -> str:
    return hmac.new(settings.secret_key.encode(),
                    f"vmos-frame:{nonce}:{expires}".encode(), hashlib.sha256).hexdigest()


def normalize_frame(data: bytes) -> bytes:
    if not 0 < len(data) <= MAX_FRAME_BYTES or not data.startswith((b'\x89PNG\r\n\x1a\n', b'\xff\xd8\xff')):
        raise ValueError("Invalid frame")
    try:
        with Image.open(BytesIO(data)) as image:
            if (not 200 <= image.width <= 4096 or not 200 <= image.height <= 8192
                    or image.width * image.height > 16_000_000):
                raise ValueError("Unsupported frame dimensions")
            image.load()
            result = image.convert("RGB").resize((1080, 2400), Image.Resampling.LANCZOS)
            output = BytesIO()
            result.save(output, "JPEG", quality=90)
            return output.getvalue()
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
        raise ValueError("Invalid frame") from exc


def cleanup_directory(directory: Path) -> None:
    parent = root().resolve()
    if (directory.is_symlink() or directory.parent.resolve() != parent
            or not _NONCE.fullmatch(directory.name)):
        return
    for name in ("pending", "receiving", "frame.tmp", "frame.jpg"):
        path = directory / name
        if path.is_file() and not path.is_symlink():
            path.unlink(missing_ok=True)
    try:
        directory.rmdir()
    except OSError:
        pass


def cleanup_expired() -> None:
    for directory in list(root().iterdir())[:100]:
        try:
            if (directory.is_dir() and not directory.is_symlink()
                    and directory.stat().st_mtime < time.time() - FRAME_TTL - 30):
                cleanup_directory(directory)
        except FileNotFoundError:
            # Another capture can finish and remove its directory meanwhile.
            continue


@dataclass(frozen=True)
class FrameRequest:
    nonce: str
    expires: int
    directory: Path

    @property
    def token(self) -> str:
        return f"{self.expires}.{signature(self.nonce, self.expires)}"


def create_request(pad_code: str) -> FrameRequest:
    cleanup_expired()
    nonce = secrets.token_hex(16)
    expires = int(time.time()) + FRAME_TTL
    directory = root() / nonce
    directory.mkdir(mode=0o700)
    (directory / "pending").write_text(json.dumps({"pad": pad_code, "expires": expires}), encoding="utf-8")
    return FrameRequest(nonce, expires, directory)


def claim_request(nonce: str, token: str) -> Path | None:
    if not _NONCE.fullmatch(nonce) or len(token) > 100:
        return None
    try:
        raw_expiry, mac = token.split(".")
        expiry = int(raw_expiry)
        if (not re.fullmatch(r"[0-9a-f]{64}", mac)
                or not 0 < expiry - time.time() <= FRAME_TTL
                or not hmac.compare_digest(mac, signature(nonce, expiry))):
            return None
        directory = root() / nonce
        if directory.is_symlink():
            return None
        pending = directory / "pending"
        metadata = json.loads(pending.read_text(encoding="utf-8"))
        if metadata["expires"] != expiry:
            return None
        pending.rename(directory / "receiving")  # atomic one-use claim
        return directory
    except (OSError, ValueError, KeyError):
        return None


def callback_origin() -> str | None:
    base = settings.vmos_transfer_base_url.rstrip("/")
    parsed = urlsplit(base)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
        return None
    return base


async def capture(vmos, pad_code: str) -> bytes:
    base = callback_origin()
    if base is None:
        raise ValueError("Frame callback origin is not configured")
    request = create_request(pad_code)
    url = f"{base}/api/vmos/transfer/frame/{request.nonce}"
    # The token is in a header, not a logged URL. All shell variables are
    # constant arguments or shell-quoted configuration; no user text enters it.
    command = ("screencap -p | curl --silent --show-error --fail "
               "--connect-timeout 5 --max-time 12 -X POST "
               "-H 'Content-Type: image/png' "
               f"-H {shlex.quote('X-Vmos-Frame-Token: '+request.token)} "
               f"--data-binary @- {shlex.quote(url)} >/dev/null")
    try:
        try:
            async with asyncio.timeout(35):
                await vmos.phone_command(pad_code, command, timeout=30)
        except Exception:
            # VMOS task polling may time out after the authenticated image
            # reached our API. The nonce's frame remains the source of truth.
            pass
        path = request.directory / "frame.jpg"
        if time.time() >= request.expires or not path.is_file() or path.stat().st_size > MAX_FRAME_BYTES:
            raise ValueError("Fresh frame callback did not arrive")
        data = path.read_bytes()
        if not data.startswith(b'\xff\xd8\xff'):
            raise ValueError("Invalid frame callback")
        return data
    finally:
        cleanup_directory(request.directory)
