"""Уведомления и их доставка в Telegram (ТЗ 4.3)."""

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import NotificationKind, User
from app.services import telegram
from app.services.notifications import notify


@pytest.fixture
def sent(monkeypatch) -> list[tuple[int, str]]:
    """Перехватываем отправку, чтобы не ходить в сеть."""
    outbox: list[tuple[int, str]] = []

    async def fake_send(chat_id: int, text: str) -> bool:
        outbox.append((chat_id, text))
        return True

    monkeypatch.setattr(settings, "telegram_bot_token", "test-token")
    monkeypatch.setattr(telegram, "send_message", fake_send)
    return outbox


async def user_with_chat(auth_client, chat_id: str | None = "555000111") -> User:
    if chat_id is not None:
        await auth_client.patch("/auth/me", json={"telegramChatId": chat_id})
    async with SessionMaker() as session:
        return await session.scalar(select(User))


async def test_error_reaches_telegram(auth_client, sent):
    user = await user_with_chat(auth_client)

    async with SessionMaker() as session:
        await notify(
            session, user.id, NotificationKind.error, "Аккаунт на паузе", "@bot: капча"
        )
        await session.commit()

    assert sent == [(555000111, "Аккаунт на паузе\n\n@bot: капча")]


async def test_routine_events_stay_in_the_interface(auth_client, sent):
    """«Проект смонтирован» — не повод доставать телефон."""
    user = await user_with_chat(auth_client)

    async with SessionMaker() as session:
        await notify(session, user.id, NotificationKind.success, "Проект смонтирован")
        await session.commit()

    assert sent == []


async def test_recovery_is_sent_explicitly(auth_client, sent):
    """Восстановление аккаунта — событие из списка ТЗ 4.3, хоть и радостное."""
    user = await user_with_chat(auth_client)

    async with SessionMaker() as session:
        await notify(
            session, user.id, NotificationKind.success,
            "Аккаунт восстановился", "@bot: охват вернулся", telegram=True,
        )
        await session.commit()

    assert len(sent) == 1
    assert "восстановил" in sent[0][1].lower()


async def test_without_chat_id_nothing_is_sent(auth_client, sent):
    user = await user_with_chat(auth_client, chat_id=None)

    async with SessionMaker() as session:
        await notify(session, user.id, NotificationKind.error, "Ошибка", "текст")
        await session.commit()

    assert sent == []


async def test_without_token_delivery_is_disabled(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "telegram_bot_token", "")

    assert telegram.enabled() is False


async def test_notification_is_stored_even_when_telegram_fails(auth_client, monkeypatch):
    """Мессенджер недоступен — уведомление всё равно должно быть в ленте."""
    async def broken(chat_id: int, text: str) -> bool:
        return False

    monkeypatch.setattr(settings, "telegram_bot_token", "test-token")
    monkeypatch.setattr(telegram, "send_message", broken)
    user = await user_with_chat(auth_client)

    async with SessionMaker() as session:
        await notify(session, user.id, NotificationKind.error, "Ошибка", "текст")
        await session.commit()

    items = (await auth_client.get("/notifications")).json()
    assert any(item["title"] == "Ошибка" for item in items)
