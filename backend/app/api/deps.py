"""Зависимости FastAPI: текущий пользователь и работа с cookie сессии.

Токен принимается двумя способами: httpOnly cookie (так ходит фронтенд, ТЗ 5.2)
и заголовок `Authorization: Bearer` (так удобнее в Postman, ТЗ 1.3).
"""

from typing import Annotated

from fastapi import Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import Conflict, Unauthorized
from app.core.security import (
    create_access_token,
    decode_access_payload,
    пора_продлить,
    user_id_from,
)
from app.db.base import get_session
from app.db.models import User

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _extract_token(request: Request) -> str:
    header = request.headers.get("Authorization", "")
    if header.startswith("Bearer "):
        return header[7:].strip()
    cookie = request.cookies.get(settings.cookie_name)
    if cookie:
        return cookie
    raise Unauthorized()


async def get_current_user(
    request: Request, response: Response, session: SessionDep
) -> User:
    """Текущий пользователь плюс продление сессии.

    Сессия скользящая: у работающего человека кука переставляется с новым
    сроком, и он не выпадает посреди дела. До 11.09.2026 токен жил ровно семь
    суток от входа и умирал внезапно — все запросы начинали отвечать 401, а
    интерфейс показывал это как ошибку загрузки, а не как «войдите заново».

    Продление не касается входа по заголовку `Authorization`: там куки нет и
    ставить её некому — этим ходят из Postman, срок обновляется новым входом.
    """
    payload = decode_access_payload(_extract_token(request))
    user = await session.get(User, user_id_from(payload))
    if user is None:
        raise Unauthorized("Пользователь не найден", "USER_NOT_FOUND")
    expected_user = request.headers.get("x-active-user-id")
    if expected_user and expected_user != str(user.id):
        raise Conflict("Пользователь был переключён в другой вкладке", "ACTIVE_USER_CHANGED")

    if settings.cookie_name in request.cookies and пора_продлить(payload):
        set_auth_cookie(response, create_access_token(user.id))
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


async def user_from_websocket(websocket, session: AsyncSession) -> User | None:
    """Пользователь по куке websocket-соединения. None — не пускать.

    Отдельно от `get_current_user`: у websocket нет `Request`, а поднимать
    исключение здесь нельзя — рукопожатие уже состоялось, и клиенту нужен
    внятный код закрытия, а не 500.
    """
    токен = websocket.cookies.get(settings.cookie_name)
    if not токен:
        заголовок = websocket.headers.get("authorization", "")
        токен = заголовок[7:].strip() if заголовок.startswith("Bearer ") else ""
    if not токен:
        return None
    try:
        payload = decode_access_payload(токен)
        user_id = user_id_from(payload)
    except Unauthorized:
        return None
    return await session.get(User, user_id)


def set_auth_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        settings.cookie_name,
        token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=settings.access_token_ttl_min * 60,
        path="/",
    )


def clear_auth_cookie(response: Response) -> None:
    response.delete_cookie(settings.cookie_name, path="/")
