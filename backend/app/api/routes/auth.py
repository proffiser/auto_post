"""Авторизация и профиль (ТЗ 1.3, 5.2)."""

from uuid import UUID

from fastapi import APIRouter, Request, Response, status
from sqlalchemy import select

from app.api.deps import CurrentUser, SessionDep, clear_auth_cookie, set_auth_cookie
from app.core.config import settings
from app.core.errors import ApiError, Conflict, Invalid, Unauthorized
from app.core.security import (create_access_token, create_browser_accounts_token,
                               decode_access_token, decode_browser_accounts_token,
                               hash_password, verify_password)
from app.db.models import User
from app.schemas.auth import (LoginIn, PasswordChangeIn, ProfilePatch, RegisterIn,
                              SwitchAccountIn, UserOut)

router = APIRouter(prefix="/auth", tags=["auth"])


def _browser_accounts(request: Request) -> list[UUID]:
    ids = decode_browser_accounts_token(
        request.cookies.get(f"{settings.cookie_name}_accounts", ""))
    active_token = request.cookies.get(settings.cookie_name)
    if active_token:
        try:
            active_id = decode_access_token(active_token)
            if active_id not in ids:
                ids.append(active_id)
        except Unauthorized:
            pass
    return ids[-5:]


def _set_browser_accounts(response: Response, ids: list[UUID]) -> None:
    response.set_cookie(
        f"{settings.cookie_name}_accounts",
        create_browser_accounts_token(ids[-5:]),
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=settings.access_token_ttl_min * 60,
        path="/",
    )


def _remember_account(request: Request, response: Response, user_id: UUID) -> None:
    ids = [known for known in _browser_accounts(request) if known != user_id]
    _set_browser_accounts(response, [*ids, user_id])


@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def register(payload: RegisterIn, request: Request, response: Response,
                   session: SessionDep) -> UserOut:
    email = payload.email.lower()
    exists = await session.scalar(select(User.id).where(User.email == email))
    if exists:
        raise Conflict("Пользователь с таким email уже зарегистрирован", "EMAIL_TAKEN")

    user = User(
        email=email,
        password_hash=hash_password(payload.password),
        name=payload.name.strip() or email.split("@")[0],
    )
    session.add(user)
    await session.commit()

    set_auth_cookie(response, create_access_token(user.id))
    _remember_account(request, response, user.id)
    return UserOut.of(user)


@router.post("/login", response_model=UserOut)
async def login(payload: LoginIn, request: Request, response: Response,
                session: SessionDep) -> UserOut:
    user = await session.scalar(select(User).where(User.email == payload.email.lower()))
    # Один и тот же текст на «нет такого email» и «неверный пароль» —
    # иначе форма превращается в проверялку существующих адресов.
    if user is None or not verify_password(payload.password, user.password_hash):
        raise Unauthorized("Неверный email или пароль", "INVALID_CREDENTIALS")

    set_auth_cookie(response, create_access_token(user.id))
    _remember_account(request, response, user.id)
    return UserOut.of(user)


@router.get("/sessions")
async def browser_sessions(request: Request, response: Response, user: CurrentUser,
                           session: SessionDep) -> dict:
    ids = _browser_accounts(request)
    if user.id not in ids:
        ids.append(user.id)
    known = {item.id: item for item in await session.scalars(
        select(User).where(User.id.in_(ids)))}
    ids = [user_id for user_id in ids if user_id in known][-5:]
    _set_browser_accounts(response, ids)
    return {"activeId": str(user.id), "users": [UserOut.of(known[user_id]) for user_id in ids]}


@router.post("/switch", response_model=UserOut)
async def switch_account(payload: SwitchAccountIn, request: Request, response: Response,
                         user: CurrentUser, session: SessionDep) -> UserOut:
    ids = _browser_accounts(request)
    if payload.user_id not in ids:
        raise ApiError("Сначала войдите в этот аккаунт по паролю", "ACCOUNT_NOT_IN_BROWSER", 403)
    target = await session.get(User, payload.user_id)
    if target is None:
        raise ApiError("Аккаунт больше не доступен", "ACCOUNT_NOT_IN_BROWSER", 403)
    set_auth_cookie(response, create_access_token(target.id))
    _set_browser_accounts(response, ids)
    return UserOut.of(target)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout() -> Response:
    # Куку снимаем на том же объекте, который уходит клиенту, иначе заголовок
    # Set-Cookie теряется.
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    clear_auth_cookie(response)
    response.delete_cookie(f"{settings.cookie_name}_accounts", path="/")
    return response


@router.get("/me", response_model=UserOut)
async def me(user: CurrentUser) -> UserOut:
    return UserOut.of(user)


@router.patch("/me", response_model=UserOut)
async def update_me(payload: ProfilePatch, user: CurrentUser, session: SessionDep) -> UserOut:
    if payload.name is not None:
        user.name = payload.name.strip()
    if payload.role is not None:
        user.role = payload.role.strip()
    if payload.email is not None:
        email = payload.email.lower()
        if email != user.email:
            taken = await session.scalar(select(User.id).where(User.email == email))
            if taken:
                raise Conflict("Этот email уже занят", "EMAIL_TAKEN")
            user.email = email
    if payload.telegram_chat_id is not None:
        raw = payload.telegram_chat_id.strip()
        if not raw:
            user.telegram_chat_id = None
        else:
            try:
                user.telegram_chat_id = int(raw)
            except ValueError as e:
                raise Invalid("Telegram chat id — это число", "INVALID_CHAT_ID") from e

    await session.commit()
    return UserOut.of(user)


@router.post("/password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    payload: PasswordChangeIn, user: CurrentUser, session: SessionDep
) -> Response:
    if not verify_password(payload.current, user.password_hash):
        raise Unauthorized("Текущий пароль неверен", "WRONG_PASSWORD")
    user.password_hash = hash_password(payload.next)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
