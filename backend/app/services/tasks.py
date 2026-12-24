"""Фоновые задачи (ТЗ 1.2): APScheduler + asyncio, без Celery на MVP.

Постановка задачи спрятана за `enqueue(task, **params)` — когда упрёмся в
нагрузку и переедем на Celery, меняется только тело `enqueue`, а вызовы по
коду остаются прежними.

Требования ТЗ, которые здесь реализованы:
* идемпотентность — повторный вызов с теми же параметрами, пока задача
  выполняется, ничего не создаёт;
* ретраи — до трёх повторов с задержками 30с / 2м / 10м;
* результат пишется в `logs` и меняет статус сущности (это делает обработчик).
"""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

from loguru import logger

from app.core.config import settings
from app.services import browser_priority

Handler = Callable[..., Awaitable[None]]

# Задержки перед повторами после неудачной попытки (ТЗ 1.2).
RETRY_DELAYS: tuple[int, ...] = (30, 120, 600)


class TerminalTaskError(RuntimeError):
    """Ошибка, которую повтор не исправит: капча, бан, отказ площадки.

    Ретраить такое — жечь аккаунт впустую (ТЗ 3.3), поэтому задача снимается
    после первой же попытки.
    """


_handlers: dict[str, Handler] = {}
# Свои задержки повторов у задач, где ТЗ задаёт их отдельно (постинг — 5 минут).
_retry_delays: dict[str, tuple[int, ...]] = {}
# Ключ задачи → выполняющаяся корутина. Из этого же словаря берётся ответ на
# вопрос «такая задача уже в работе?» и возможность её снять.
_running: dict[str, asyncio.Task] = {}
_tasks: set[asyncio.Task] = set()


def task(name: str, retry_delays: tuple[int, ...] | None = None) -> Callable[[Handler], Handler]:
    """Зарегистрировать обработчик задачи под именем."""

    def decorator(fn: Handler) -> Handler:
        _handlers[name] = fn
        if retry_delays is not None:
            _retry_delays[name] = retry_delays
        return fn

    return decorator


def _key(name: str, params: dict[str, Any]) -> str:
    return f"{name}:" + ",".join(f"{k}={params[k]}" for k in sorted(params))


async def enqueue(name: str, **params: Any) -> bool:
    """Поставить задачу в работу. Возвращает False, если она не запустилась.

    В роли `api` (сервис `app` из ТЗ 7.2) фоновую работу не делаем: состояние
    уже записано в базу, а подберёт его сервис `poster` — он опрашивает базу
    сам. Брокер очередей на MVP не заводим, ТЗ откладывает Celery в v2.
    """
    handler = _handlers.get(name)
    if handler is None:
        raise KeyError(f"Задача {name} не зарегистрирована")

    if not settings.runs_background_work:
        logger.bind(module=name).debug(f"Роль {settings.role}: задачу {name} заберёт воркер")
        return False

    key = _key(name, params)
    if key in _running:
        logger.bind(module=name).debug(f"Задача уже выполняется, пропуск: {key}")
        return False

    runner = asyncio.create_task(_run_with_retries(name, handler, key, params))
    _running[key] = runner
    # Держим ссылку, иначе сборщик мусора может убить задачу на полпути.
    _tasks.add(runner)
    runner.add_done_callback(_tasks.discard)
    return True


async def restart(name: str, **params: Any) -> bool:
    """Перезапустить задачу с нуля, сняв текущую.

    Нужно там, где повтор просит пользователь: идемпотентность защищает от
    случайных дублей, но осознанный «пересобрать заново» она бы съела, и
    задача доработала бы на старых данных.
    """
    await cancel(name, **params)
    return await enqueue(name, **params)


def выполняется(name: str, **params: Any) -> bool:
    """Крутится ли сейчас такая задача в этом процессе.

    Нужно тому, кто чинит зависшие записи: живую попытку трогать нельзя, а
    отличить её от брошенной по самой записи невозможно — статус у них один.
    """
    runner = _running.get(_key(name, params))
    return runner is not None and not runner.done()


async def cancel(name: str, **params: Any) -> bool:
    """Снять выполняющуюся задачу. False — такой задачи в работе не было."""
    runner = _running.get(_key(name, params))
    if runner is None or runner.done():
        return False
    runner.cancel()
    with suppress(asyncio.CancelledError):
        await runner
    return True


async def _run_with_retries(
    name: str, handler: Handler, key: str, params: dict[str, Any]
) -> None:
    log = logger.bind(module=name)
    delays = _retry_delays.get(name, RETRY_DELAYS)
    try:
        for attempt in range(len(delays) + 1):
            posting = name == "posting"
            if posting:
                browser_priority.posting_started()
            try:
                await handler(**params)
                return
            except asyncio.CancelledError:
                raise
            except TerminalTaskError as exc:
                log.error(f"Задача {key} остановлена без повторов: {exc}")
                return
            except Exception as exc:  # noqa: BLE001 — фоновая задача не должна ронять процесс
                if attempt == len(delays):
                    log.error(f"Задача {key} провалена после {attempt + 1} попыток: {exc}")
                    return
                delay = delays[attempt]
                log.warning(f"Задача {key} упала ({exc}), повтор через {delay}с")
            finally:
                if posting:
                    browser_priority.posting_finished()
            await asyncio.sleep(delay)
    finally:
        _running.pop(key, None)


async def wait_idle(timeout: float = 30) -> None:
    """Дождаться завершения запущенных задач — используется при остановке
    приложения и в тестах."""
    if not _tasks:
        return
    await asyncio.wait(set(_tasks), timeout=timeout)


async def cancel_all() -> None:
    """Снять всё, что в работе. Нужно при остановке приложения: незавершённые
    задачи не должны переживать закрытие пула соединений."""
    pending = set(_tasks)
    for item in pending:
        item.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    _tasks.clear()
    _running.clear()
