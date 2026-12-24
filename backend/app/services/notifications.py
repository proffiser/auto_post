"""Создание уведомлений для интерфейса и дублирование их в Telegram (ТЗ 4.3)."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Notification, NotificationKind, User
from app.services import telegram as telegram_api

# Мелочи вроде «проект смонтирован» в мессенджер не шлём — там должно быть
# только то, ради чего стоит открывать телефон (ТЗ 4.3).
TELEGRAM_KINDS = (NotificationKind.warning, NotificationKind.error)


async def notify(
    session: AsyncSession,
    user_id: UUID,
    kind: NotificationKind,
    title: str,
    body: str = "",
    account_id: UUID | None = None,
    telegram: bool | None = None,
) -> Notification:
    """Добавить уведомление в сессию. Коммит — на вызывающей стороне.

    `telegram` перебивает правило по типу: так в мессенджер попадает,
    например, восстановление аккаунта — событие радостное, но важное (ТЗ 4.3).
    """
    item = Notification(
        user_id=user_id,
        kind=kind,
        title=title,
        body=body,
        account_id=account_id,
    )
    session.add(item)

    send = kind in TELEGRAM_KINDS if telegram is None else telegram
    if send and telegram_api.enabled():
        chat_id = await session.scalar(select(User.telegram_chat_id).where(User.id == user_id))
        if chat_id:
            await telegram_api.send_message(int(chat_id), f"{title}\n\n{body}".strip())

    return item
