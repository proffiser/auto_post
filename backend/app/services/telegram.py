"""Уведомления в Telegram (ТЗ 4.3, нужны уже в Фазе 3 по таблице ошибок 3.3).

Обвязка из insta_auto_men сводилась к «отправить текст в чат по chat_id» —
ровно это здесь и есть, но одним HTTP-запросом к Bot API вместо зависимости
python-telegram-bot: тащить библиотеку ради sendMessage незачем.

Адресат — `users.telegram_chat_id`. Нет токена или chat_id — молча пропускаем:
уведомление всё равно осталось в таблице `notifications` и видно в интерфейсе.
"""

import httpx
from loguru import logger

from app.core.config import settings

MODULE = "notifications"
API_URL = "https://api.telegram.org/bot{token}/sendMessage"
TIMEOUT = 15


def enabled() -> bool:
    return bool(settings.telegram_bot_token.strip())


async def send_message(chat_id: int, text: str) -> bool:
    """Отправить текст в чат. False — не отправилось (причина в логе)."""
    if not enabled():
        return False

    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.post(
                API_URL.format(token=settings.telegram_bot_token),
                json={
                    "chat_id": chat_id,
                    "text": text,
                    "disable_web_page_preview": True,
                },
            )
    except httpx.HTTPError as e:
        logger.bind(module=MODULE).warning(f"Telegram недоступен: {e}")
        return False

    if response.status_code != 200:
        logger.bind(module=MODULE).warning(
            f"Telegram отклонил сообщение: HTTP {response.status_code} {response.text[:200]}"
        )
        return False
    return True
