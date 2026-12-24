"""Публикация через Postmypost — вторая ветка доставки.

Переводчик между нашим миром и их: берёт тот же `(Account, Path, str)`, что и
браузерный публикатор, и возвращает тот же `PublishResult`. Благодаря этому
`publish_post` о существовании второй ветки не знает вовсе — разбор делает
таблица `ПУБЛИКАТОРЫ` в `posting.py`.

Чем эта ветка отличается по сути. Браузер водит интерфейс площадки и потому
упирается в вёрстку, сессии, прокси и капчи. Здесь ничего этого нет: файл
уходит в их хранилище, публикация создаётся запросом, а до площадки добирается
её официальным API. Взамен появляется зависимость от стороннего сервиса и
требование заранее подключить там аккаунт — через их интерфейс, не через API.

Почему `external_ref`, а не логин. У них аккаунт адресуется числовым `id`
(`account_ids`), и логин с ним не совпадает: у `narezushki` это было 2286151.
Идентификатор проставляется в карточке аккаунта.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path

from loguru import logger

from app.services import postmypost as pmp
from app.services.publisher import Account, ErrorKind, PublishError, PublishResult
from app.services.tiktok_publisher import канонический_адрес

MODULE = "posting"

# Сколько ждём, пока их очередь доведёт публикацию до площадки. Дольше ждать
# смысла нет: дальше исход всё равно узнаём отдельной задачей, которая добивает
# `pending_review`.
ОЖИДАНИЕ_СЕК = 900.0
ШАГ_ОПРОСА = 20.0


def _вид_ошибки(e: pmp.PostmypostError) -> ErrorKind:
    """Их отказ в нашу классификацию (таблица ТЗ 3.3).

    Смысл перевода — чтобы `posting` реагировал на сбой второй ветки так же
    осмысленно, как на сбой первой: что повторять, что считать терминальным,
    за что снимать аккаунт с линии.
    """
    текст = (e.сообщение or "").lower()
    if e.код in (401, 403):
        return ErrorKind.auth
    # Их формулировка ровно такая: «Вы пытаетесь опубликовать пост в аккаунт,
    # который сейчас не подключён к проекту».
    if "не подключ" in текст or "not connected" in текст:
        return ErrorKind.auth
    if e.код == 429 or e.код >= 500:
        return ErrorKind.timeout
    if e.код == 422:
        return ErrorKind.rejected
    return ErrorKind.unknown


def _ссылка(состояние: dict) -> str | None:
    """Настоящий адрес ролика из их ответа, если он там есть.

    Сразу после выхода в `posts[].url` часто лежит их заготовка, а не адрес —
    см. `настоящая_ссылка`. Тогда считаем, что ссылки нет: публикация уйдёт
    ждать площадку, а адрес доищет подтверждение.
    """
    for пост in состояние.get("posts") or []:
        адрес = pmp.настоящая_ссылка(пост.get("url"))
        if адрес:
            return адрес
    return None


def publish_sync(account: Account, video_path: Path, caption: str) -> tuple[PublishResult, dict]:
    """Выложить ролик через Postmypost.

    Второй элемент пары — снимок сессии, как у браузерного публикатора. Здесь
    он всегда пустой: своей сессии у этой ветки нет, аккаунт живёт в их
    кабинете. Пустой снимок до базы не доедет — `годная_сессия` его отсеет, и
    сохранённая браузерная сессия останется нетронутой.
    """
    log = logger.bind(module=MODULE)
    if not video_path.exists():
        raise PublishError(ErrorKind.unknown, f"Файл не найден: {video_path}")
    if not account.external_ref:
        raise PublishError(
            ErrorKind.auth,
            f"У {account.login} не указан идентификатор аккаунта в Postmypost — "
            f"подключите аккаунт в их кабинете и впишите его id в карточку.",
        )

    try:
        with pmp.Клиент() as клиент:
            file_id = клиент.загрузить(video_path)
            log.info(f"{account.login}: файл принят Postmypost, file_id {file_id}")

            публикация = клиент.создать(
                account_id=int(account.external_ref),
                file_id=file_id,
                # Сейчас: очередь у них своя, и держать ролик до нашего срока
                # незачем — момент публикации выбрал наш планировщик, когда
                # поставил задачу.
                когда=datetime.now(UTC),
                подпись=caption,
            )
            pid = публикация["id"]
            log.info(f"{account.login}: публикация {pid} создана, ждём выхода")

            предел = time.monotonic() + ОЖИДАНИЕ_СЕК
            состояние = публикация
            while time.monotonic() < предел:
                статус = состояние.get("publication_status")
                if статус == pmp.ОПУБЛИКОВАНА:
                    ссылка = _ссылка(состояние)
                    log.info(f"{account.login}: опубликовано: {ссылка or 'без ссылки'}")
                    # Без ссылки не объявляем выход состоявшимся: пусть её
                    # доищет `confirm_pending_posts`, как у TikTok.
                    return (
                        PublishResult(
                            post_url=ссылка,
                            ждёт_проверки=not ссылка,
                            внешний_id=str(pid),
                        ),
                        {},
                    )
                if статус == pmp.ОШИБКА:
                    raise PublishError(
                        ErrorKind.rejected,
                        f"Postmypost сообщает об ошибке публикации {pid}",
                    )
                time.sleep(ШАГ_ОПРОСА)
                состояние = клиент.состояние(pid)

            # Не дождались — это не отказ: их очередь могла просто растянуться,
            # а ролик уже у площадки. Повторять публикацию здесь опаснее, чем
            # подождать: второй заход выложил бы то же самое дважды.
            log.info(f"{account.login}: публикация {pid} ещё в очереди Postmypost")
            return PublishResult(post_url=None, ждёт_проверки=True, внешний_id=str(pid)), {}

    except pmp.PostmypostError as e:
        raise PublishError(_вид_ошибки(e), f"Postmypost: {e.сообщение}") from e


async def publish(account: Account, video_path: Path, caption: str) -> tuple[PublishResult, dict]:
    """Асинхронная обёртка: сеть и ожидание уходят в поток."""
    return await pmp.в_потоке(publish_sync, account, video_path, caption)


def подтвердить_sync(account: Account, номер_публикации: str | None) -> tuple[str | None, bool]:
    """Вышел ли наконец ролик. Для публикаций, застрявших в `pending_review`.

    Спрашиваем **саму публикацию** по её номеру у них. Раньше здесь искали
    ссылку в их аналитике — и это не работало: аналитика отстаёт примерно на
    сутки, 24.09.2026 четыре публикации провисели без ссылок от двух до
    тринадцати часов, хотя ролики вышли.

    Дальше разбираем адрес в три шага, потому что их поле проходит три
    состояния:

    1. заготовка `@/video/v_pub_url~v2-1.<число>` — ролика ещё нет, ждём;
       число внутри не номер ролика, проверено через oEmbed;
    2. `@/video/<номер>` — номер настоящий, имени автора нет и не будет;
       собираем канонический адрес через oEmbed, он же отдаёт подлинное имя;
    3. готовый адрес — берём как есть.
    """
    if not номер_публикации:
        return None, False
    with pmp.Клиент(таймаут=120.0) as клиент:
        состояние = клиент.состояние(int(номер_публикации))

    # Уже полный адрес — ничего достраивать не надо.
    готовый = _ссылка(состояние)
    if готовый:
        return готовый, True

    for пост in состояние.get("posts") or []:
        номер = pmp.номер_ролика(пост.get("url"))
        if not номер:
            continue
        адрес = канонический_адрес(номер, account.login)
        if адрес:
            return адрес, True
        # Номер есть, а ролика по нему нет: площадка ещё не выпустила.
        return None, False
    return None, False


async def подтвердить(account: Account, номер_публикации: str | None = None):
    return await pmp.в_потоке(подтвердить_sync, account, номер_публикации)
