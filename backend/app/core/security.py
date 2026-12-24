"""Пароли пользователей платформы (bcrypt) и JWT (ТЗ 7.1, 5.2)."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import bcrypt
import jwt

from app.core.config import settings
from app.core.errors import Unauthorized

_ALGORITHM = "HS256"
# bcrypt режет вход на 72 байтах — обрезаем сами, чтобы длинный пароль
# не падал с ValueError на новых версиях библиотеки.
_MAX_PASSWORD_BYTES = 72


def hash_password(password: str) -> str:
    raw = password.encode("utf-8")[:_MAX_PASSWORD_BYTES]
    return bcrypt.hashpw(raw, bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    raw = password.encode("utf-8")[:_MAX_PASSWORD_BYTES]
    try:
        return bcrypt.checkpw(raw, password_hash.encode("utf-8"))
    except ValueError:
        # Битый хэш в БД — считаем пароль неверным, а не роняем запрос.
        return False


def create_access_token(user_id: UUID) -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=settings.access_token_ttl_min)).timestamp()),
    }
    return jwt.encode(payload, settings.secret_key, algorithm=_ALGORITHM)


def create_browser_accounts_token(user_ids: list[UUID]) -> str:
    """Signed browser-only list of accounts already authenticated by password."""
    now = datetime.now(UTC)
    return jwt.encode({
        "kind": "browser_accounts",
        "users": [str(user_id) for user_id in user_ids],
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=settings.access_token_ttl_min)).timestamp()),
    }, settings.secret_key, algorithm=_ALGORITHM)


def decode_browser_accounts_token(token: str) -> list[UUID]:
    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=[_ALGORITHM])
        if payload.get("kind") != "browser_accounts" or not isinstance(payload.get("users"), list):
            return []
        users = payload["users"]
        if len(users) > 5:
            return []
        return list(dict.fromkeys(UUID(value) for value in users if isinstance(value, str)))
    except (jwt.PyJWTError, ValueError, TypeError):
        return []


def decode_access_payload(token: str) -> dict:
    """Разобрать токен целиком. Истёкший или битый → 401."""
    try:
        return jwt.decode(token, settings.secret_key, algorithms=[_ALGORITHM])
    except jwt.ExpiredSignatureError as e:
        raise Unauthorized("Сессия истекла, войдите заново", "TOKEN_EXPIRED") from e
    except jwt.PyJWTError as e:
        raise Unauthorized("Недействительный токен", "TOKEN_INVALID") from e


def user_id_from(payload: dict) -> UUID:
    try:
        return UUID(payload["sub"])
    except (KeyError, ValueError) as e:
        raise Unauthorized("Недействительный токен", "TOKEN_INVALID") from e


def decode_access_token(token: str) -> UUID:
    """Достать user_id из токена. Истёкший или битый токен → 401,
    фронтенд по нему уводит на вход (ТЗ 5.2)."""
    return user_id_from(decode_access_payload(token))


def пора_продлить(payload: dict) -> bool:
    """Пройдена ли половина срока жизни токена.

    Продлеваем именно с середины, а не на каждом запросе: иначе кука
    переставлялась бы десятки раз на одну загрузку страницы. И не в самом
    конце — иначе длинная операция (загрузка пачки роликов) может начаться на
    живом токене и закончиться на мёртвом.
    """
    выдан, истекает = payload.get("iat"), payload.get("exp")
    if not выдан or not истекает or истекает <= выдан:
        return False
    сейчас = datetime.now(UTC).timestamp()
    return (сейчас - выдан) / (истекает - выдан) >= 0.5
