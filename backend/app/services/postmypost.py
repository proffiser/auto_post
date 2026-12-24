"""Тонкий слой над REST API Postmypost (v4.1).

Зачем он нужен. Postmypost публикует **официальными API площадок**, а наш
публикатор водит браузер по интерфейсу. Это две разные ветки доставки, и они
работают одновременно: сравнение одной с другой — то, ради чего разделение и
заведено. Кроме того их аналитика служит общим прибором для обеих веток: своих
метрик у нас негусто (просмотры и лайки, без охвата), а для TikTok нет вообще
никаких.

Здесь только транспорт: запрос, разбор ответа, ожидание. Ничего про наши
публикации и аккаунты — это `pmp_publisher.py`.

**Всё, что ниже, снято с живого API 16–17.09.2026**, а не взято из
документации: их страницы со схемами рендерятся скриптом и наружу не читаются.
Сервер, впрочем, сам называет недостающие поля — по одному на запрос, — и
контракт собран так.

Что оказалось не тем, чем кажется:

* `/upload/complete` принимает `id` **строкой запроса**, а не телом;
* `post_at` — строго ISO 8601 с `T` и зоной: `2026-09-20 12:00:00`
  отклоняется с «does not match format date-time»;
* `publication_status` — **число**, не строка (5 «запланировано»);
* `details` — **массив**, по объекту на аккаунт;
* аналитика публикаций за диапазон больше пары дней падает с ошибкой **на их
  стороне**: их собственный ответ не проходит их же схему. Обходится запросом
  по дням, см. `аналитика_публикаций`.
"""

from __future__ import annotations

import asyncio
import re
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any

import httpx
from loguru import logger

from app.core.config import settings

MODULE = "postmypost"

# Статусы публикации у них — числа. Нужны нам четыре.
ЗАПЛАНИРОВАНА = 5
ПУБЛИКУЕТСЯ = 2
ОПУБЛИКОВАНА = 1
ОШИБКА = 3

# Тип публикации: 1 — пост, 2 — история, 4 — Reels/Shorts/клипы.
РОЛИК = 4

# Сколько ждём обработки загруженного файла на их стороне.
ОБРАБОТКА_СЕК = 180.0


class PostmypostError(RuntimeError):
    """Отказ их API. `код` — HTTP-статус, `тело` — что ответили."""

    def __init__(self, сообщение: str, код: int = 0, тело: Any = None) -> None:
        super().__init__(сообщение)
        self.сообщение = сообщение
        self.код = код
        self.тело = тело


# Признаки их внутренней заготовки вместо настоящего адреса.
#
# 24.09.2026 три публикации `darwin.w` вышли, и в `posts[].url` приехало
# `https://www.tiktok.com/@/video/v_pub_url~v2-1.7688998170163939349`: пустое
# имя после «собачки» и служебная метка вместо номера ролика. Настоящий номер
# в этой строке виден, но собирать адрес самим нельзя — проверить догадку
# нечем: TikTok отдаёт одну и ту же оболочку SPA и на живой ролик, и на
# несуществующий, так что отличить рабочий адрес от выдуманного снаружи
# невозможно.
ЗАГОТОВКИ = ("v_pub_url", "/@/")


def настоящая_ссылка(адрес: str | None) -> str | None:
    """Адрес, если он адрес. Заготовка и пустая строка — это `None`.

    Нужна в двух местах: сразу после публикации и потом, когда ссылку
    доискивает подтверждение. Хранить заготовку нельзя — по ней не откроется
    ролик и не сойдутся метрики: они сопоставляются как раз по адресу.
    """
    текст = (адрес or "").strip()
    if not текст:
        return None
    if any(признак in текст for признак in ЗАГОТОВКИ):
        return None
    return текст


# Настоящий номер ролика в их адресе: `@/video/7689166547629214996`. Имя
# автора у них остаётся пустым всегда, а номер рано или поздно появляется.
НОМЕР_РОЛИКА = re.compile(r"/video/(\d{8,})(?:[/?]|$)")


def номер_ролика(адрес: str | None) -> str | None:
    """Номер ролика из их адреса, если он там настоящий.

    Заготовку `v_pub_url~v2-1.<число>` не принимаем, и это не придирка: число
    внутри неё **не** номер ролика. 24.09.2026 проверено через oEmbed — по
    собранному из него адресу ролика не существует (код 400), тогда как по
    настоящему номеру oEmbed отдаёт и канонический адрес, и подлинное имя
    автора.

    Отсеивает её сам шаблон: после `/video/` он требует цифры, а в заготовке
    там буква. Проверкой `настоящая_ссылка` пользоваться здесь **нельзя** — она
    о другом. Она отвечает, годится ли строка как адрес для хранения, и
    отбрасывает `@/video/<номер>` из-за пустого имени автора. Номер в такой
    строке при этом настоящий: имя у них не появляется никогда, и именно из
    этого номера адрес потом и собирается.
    """
    совпадение = НОМЕР_РОЛИКА.search(адрес or "")
    return совпадение.group(1) if совпадение else None


def настроен() -> bool:
    """Есть ли токен и проект. Без них ветка `api` просто не работает."""
    return bool(settings.postmypost_token and settings.postmypost_project_id)


def _заголовки() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {settings.postmypost_token}",
        "Accept": "application/json",
    }


def _разобрать(ответ: httpx.Response) -> Any:
    """Тело ответа или внятный отказ.

    Их ошибки приходят объектом с полями `name`, `message`, `code`, `status` —
    сообщение оттуда куда полезнее кода, поэтому вытаскиваем именно его.
    """
    try:
        тело = ответ.json()
    except ValueError:
        тело = ответ.text
    if ответ.status_code >= 400:
        текст = тело.get("message") if isinstance(тело, dict) else str(тело)
        raise PostmypostError(текст or f"HTTP {ответ.status_code}", ответ.status_code, тело)
    return тело


def _подождать_лимит(ответ: httpx.Response) -> float:
    """Сколько ждать после 429. Их `Retry-After` — в секундах."""
    try:
        return max(1.0, float(ответ.headers.get("Retry-After", "5")))
    except ValueError:
        return 5.0


class Клиент:
    """Синхронный: вызывается из потока, как и публикатор браузера."""

    def __init__(self, таймаут: float | None = None) -> None:
        if not настроен():
            raise PostmypostError(
                "Postmypost не настроен: нет POSTMYPOST_TOKEN или POSTMYPOST_PROJECT_ID"
            )
        self.проект = settings.postmypost_project_id
        self.log = logger.bind(module=MODULE)
        self._c = httpx.Client(
            base_url=settings.postmypost_base,
            headers=_заголовки(),
            timeout=таймаут or settings.postmypost_timeout_sec,
        )

    def __enter__(self) -> Клиент:
        return self

    def __exit__(self, *_: object) -> None:
        self._c.close()

    # ── Запрос с оглядкой на лимиты ─────────────────────────────────────────

    def _запрос(self, метод: str, путь: str, **kw: Any) -> Any:
        """Запрос с одним повтором по 429.

        Лимиты у них скользящие: 10 запросов в минуту на загрузку и на
        создание публикации, 30 на остальное. Повтор один: если и он упёрся,
        честнее отдать отказ наверх, чем висеть в ожидании неизвестно сколько.
        """
        ответ = self._c.request(метод, путь, **kw)
        if ответ.status_code == 429:
            пауза = _подождать_лимит(ответ)
            self.log.info(f"Лимит запросов, ждём {пауза:.0f}с и повторяем {метод} {путь}")
            time.sleep(пауза)
            ответ = self._c.request(метод, путь, **kw)
        return _разобрать(ответ)

    # ── Справочники ─────────────────────────────────────────────────────────

    def аккаунты(self) -> list[dict]:
        """Подключённые аккаунты проекта: id, площадка, логин."""
        тело = self._запрос("GET", "/accounts", params={"project_id": self.проект})
        return тело.get("data", [])

    # ── Загрузка файла ──────────────────────────────────────────────────────

    def загрузить(self, файл: Path) -> int:
        """Файл в их хранилище. Возвращает `file_id` для публикации.

        Три шага: инициализация даёт подписанную форму для их S3, файл уходит
        туда напрямую (мимо их API — так он не занимает лимит запросов), потом
        подтверждение и ожидание обработки.
        """
        размер = файл.stat().st_size
        начало = self._запрос(
            "POST",
            "/upload/init",
            json={"project_id": self.проект, "name": файл.name, "size": размер},
        )
        uid = начало["id"]
        поля = [(п["key"], (None, п["value"])) for п in начало.get("fields", [])]

        t = time.time()
        with файл.open("rb") as fh:
            ответ = httpx.post(
                начало["action"],
                files=поля + [("file", (файл.name, fh, "video/mp4"))],
                timeout=settings.postmypost_timeout_sec,
            )
        if ответ.status_code >= 400:
            raise PostmypostError(
                f"Хранилище не приняло файл: HTTP {ответ.status_code}", ответ.status_code
            )
        self.log.info(f"Файл {файл.name} отдан за {time.time() - t:.1f}с, заявка {uid}")

        # `id` здесь идёт строкой запроса, а не телом: в теле сервер его не
        # видит и отвечает «Missing required argument id».
        self._запрос("POST", "/upload/complete", params={"id": uid})

        предел = time.monotonic() + ОБРАБОТКА_СЕК
        while time.monotonic() < предел:
            состояние = self._запрос("GET", "/upload/status", params={"id": uid})
            file_id = состояние.get("file_id")
            if file_id:
                return int(file_id)
            time.sleep(5)
        raise PostmypostError(f"Файл не обработался за {ОБРАБОТКА_СЕК:.0f}с (заявка {uid})")

    # ── Публикации ──────────────────────────────────────────────────────────

    @staticmethod
    def момент(когда: datetime) -> str:
        """Время в том виде, который они принимают.

        Строго ISO 8601 с `T` и зоной. Пробел вместо `T` отклоняется с
        «Value does not match format date-time of type string».
        """
        return когда.strftime("%Y-%m-%dT%H:%M:%SZ")

    def создать(
        self,
        *,
        account_id: int,
        file_id: int,
        когда: datetime,
        подпись: str = "",
        в_ленту: bool = True,
    ) -> dict:
        тело = {
            "project_id": self.проект,
            "post_at": self.момент(когда),
            "account_ids": [account_id],
            "publication_status": ЗАПЛАНИРОВАНА,
            "details": [
                {
                    "account_id": account_id,
                    "publication_type": РОЛИК,
                    "content": подпись,
                    "file_ids": [file_id],
                    "instagram_share_to_feed": в_ленту,
                }
            ],
        }
        return self._запрос("POST", "/publications", json=тело)

    def состояние(self, publication_id: int) -> dict:
        return self._запрос(
            "GET", f"/publications/{publication_id}", params={"project_id": self.проект}
        )

    # ── Аналитика ───────────────────────────────────────────────────────────

    def аналитика_аккаунта(
        self, account_id: str, с: date, по: date, метрики: str = "followers"
    ) -> list[dict]:
        тело = self._запрос(
            "GET",
            "/analytics/accounts",
            params={
                "project_id": self.проект,
                "account_id": account_id,
                "date_from": с.isoformat(),
                "date_to": по.isoformat(),
                "metrics": метрики,
            },
        )
        return тело.get("data", [])

    def аналитика_публикаций(self, account_id: str, с: date, по: date) -> list[dict]:
        """Метрики публикаций за период — по дням.

        Диапазон шире пары дней их сервер не отдаёт: падает с
        «Response validation error», то есть их собственный ответ не проходит
        их же схему. Это баг на их стороне, и обходится он поштучными
        запросами. Дни, которые не отдались, пропускаем: потерять метрики
        одного дня лучше, чем весь период.
        """
        собрано: list[dict] = []
        день = с
        while день <= по:
            try:
                тело = self._запрос(
                    "GET",
                    "/analytics/publications",
                    params={
                        "project_id": self.проект,
                        "account_id": account_id,
                        "date_from": день.isoformat(),
                        "date_to": день.isoformat(),
                    },
                )
                собрано.extend(тело.get("data", []))
            except PostmypostError as e:
                self.log.warning(f"Аналитика за {день} не отдалась: {e.сообщение}")
            день = date.fromordinal(день.toordinal() + 1)
        return собрано


async def в_потоке(функция, *доводы):
    """Синхронный клиент из асинхронного кода — как и публикатор браузера."""
    return await asyncio.to_thread(функция, *доводы)
