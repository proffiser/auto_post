"""Логирование (ТЗ 7.3): loguru в файл с ежедневной ротацией и хранением
30 дней, а WARNING+ дополнительно дублируется в таблицу `logs` (ТЗ 1.1).

Дублируем не sink-ом loguru, а явным вызовом `db_log`: sink синхронный и без
сессии БД, а нам нужна та же async-сессия, в которой идёт обработчик или
фоновая задача.
"""

import sys
import re
from uuid import UUID

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import Log

_DB_LEVELS = {"WARNING", "ERROR", "CRITICAL"}


def setup_logging() -> None:
    logger.remove()
    logger.add(
        sys.stderr,
        level=settings.log_level,
        format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | "
        "<cyan>{extra[module]: <16}</cyan> | {message}",
        filter=_ensure_module,
        diagnose=False,
    )
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    logger.add(
        settings.log_dir / "app_{time:YYYY-MM-DD}.log",
        level=settings.log_level,
        rotation="00:00",
        retention="30 days",
        encoding="utf-8",
        filter=_ensure_module,
        diagnose=False,
    )


def _ensure_module(record: dict) -> bool:
    record["extra"].setdefault("module", record["name"].split(".")[-1])
    record['message']=_redact_ai_secrets(record['message'])
    return True


def _redact_ai_secrets(message: str) -> str:
    values=[settings.openai_api_key.get_secret_value(),settings.creative_text_api_key]
    for value in values:
        if value and len(value)>=8:message=message.replace(value,'[REDACTED]')
    return re.sub(r'\bsk-[A-Za-z0-9_-]{12,}', '[REDACTED]',message)


async def db_log(
    session: AsyncSession,
    level: str,
    module: str,
    message: str,
    account_id: UUID | None = None,
) -> None:
    """Записать событие в лог-файл и, начиная с WARNING, в таблицу `logs`.

    Коммит не делаем — вызывающий код закрывает транзакцию сам.
    """
    message=_redact_ai_secrets(message)
    logger.bind(module=module).log(level, message)
    if level.upper() in _DB_LEVELS:
        session.add(
            Log(level=level.upper(), module=module, message=message, account_id=account_id)
        )
