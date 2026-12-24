"""Short-lived bearer links for VMOS to fetch an avatar from Studio storage."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import secrets
import time
from uuid import UUID

from app.core.config import settings


TRANSFER_TTL_SECONDS = 15 * 60
VIDEO_TRANSFER_TTL_SECONDS = 60 * 60


def _mint(scope: str, resource_id: str, user_id: UUID, ttl: int) -> str:
    expires = int(time.time()) + ttl
    payload = f"{scope}:{resource_id}:{user_id}:{expires}:{secrets.token_hex(12)}"
    encoded = base64.urlsafe_b64encode(payload.encode("ascii")).decode("ascii").rstrip("=")
    signature = hmac.new(settings.secret_key.encode("utf-8"),
                         encoded.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{encoded}.{signature}"


def mint_avatar_token(asset_id: UUID, user_id: UUID) -> str:
    return _mint("avatar", str(asset_id), user_id, TRANSFER_TTL_SECONDS)


def mint_video_token(post_id: int, user_id: UUID) -> str:
    if post_id < 1:
        raise ValueError("Недопустимый номер публикации")
    return _mint("video", str(post_id), user_id, VIDEO_TRANSFER_TTL_SECONDS)


def _verify(token: str, scope: str, ttl: int) -> tuple[str, UUID] | None:
    if len(token) > 512 or token.count(".") != 1:
        return None
    encoded, signature = token.split(".", 1)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", encoded) or not re.fullmatch(r"[0-9a-f]{64}", signature):
        return None
    expected = hmac.new(settings.secret_key.encode("utf-8"),
                        encoded.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        return None
    try:
        raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode("ascii")
        token_scope, resource_id, user_id, expiry, nonce = raw.split(":")
        remaining = int(expiry) - int(time.time())
        if token_scope != scope or not nonce or not 0 < remaining <= ttl:
            return None
        return resource_id, UUID(user_id)
    except (ValueError, UnicodeError, OverflowError, binascii.Error):
        return None


def verify_avatar_token(token: str) -> tuple[UUID, UUID] | None:
    result = _verify(token, "avatar", TRANSFER_TTL_SECONDS)
    if result is None:
        return None
    try:
        return UUID(result[0]), result[1]
    except ValueError:
        return None


def verify_video_token(token: str) -> tuple[int, UUID] | None:
    result = _verify(token, "video", VIDEO_TRANSFER_TTL_SECONDS)
    if result is None or not result[0].isdigit():
        return None
    post_id = int(result[0])
    return (post_id, result[1]) if post_id > 0 else None
