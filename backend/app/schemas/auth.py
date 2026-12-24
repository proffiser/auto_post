"""Схемы авторизации и профиля (ТЗ 1.3 /auth/*)."""

from pydantic import EmailStr, Field
from uuid import UUID

from app.schemas.common import CamelModel


class RegisterIn(CamelModel):
    name: str = ""
    email: EmailStr
    password: str = Field(min_length=6, max_length=200)


class LoginIn(CamelModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=200)


class SwitchAccountIn(CamelModel):
    user_id: UUID


class ProfilePatch(CamelModel):
    name: str | None = None
    email: EmailStr | None = None
    role: str | None = None
    telegram_chat_id: str | None = None


class PasswordChangeIn(CamelModel):
    current: str = Field(min_length=1, max_length=200)
    next: str = Field(min_length=6, max_length=200)


class UserOut(CamelModel):
    id: str
    name: str
    email: str
    role: str
    # В БД BIGINT, наружу строка — фронтенд держит его как строку (types.ts).
    telegram_chat_id: str | None = None

    @classmethod
    def of(cls, user) -> "UserOut":
        return cls(
            id=str(user.id),
            name=user.name,
            email=user.email,
            role=user.role,
            telegram_chat_id=str(user.telegram_chat_id) if user.telegram_chat_id else None,
        )
