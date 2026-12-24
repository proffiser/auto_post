"""Живой прогрев: аккаунт заходит, смотрит ленту, изредка реагирует.

Зачем. `warmup.py` умеет только сдерживать темп собственных публикаций.
Аккаунт при этом ничего не смотрит и ни на что не реагирует — для площадки он
выглядит как контейнер для выгрузки, а не как человек. Здесь вторая половина:
собственно активность.

Чем это отличается от донора (`insta_auto_men/logs/warmup_session.py`).
Там поведение жёсткое: ровно семь роликов, лайки на №2, №4 и №6, сохранения
на №3 и №5. Такой узор сам по себе машинный — повторяется от сеанса к
сеансу. Здесь всё, что можно, решается жребием: сколько роликов, сколько
смотреть каждый, лайкать ли, пересматривать ли, куда вообще пойти.

Что взято у донора и оправдало себя:

* **досмотр по реальной длительности** — читаем `video.duration` из DOM;
  фиксированные 25 секунд на восьмисекундном ролике выглядят нелепо;
* **ожидание порциями** с проверкой между ними — запрет ловится в момент
  появления, а не через полминуты;
* **детектор по тексту страницы** («action blocked», «попробуйте позже») —
  эти сообщения приходят на обычной странице, и проверка по адресу их не
  видит;
* **жёсткий потолок действий за сеанс** и остановка при первом подозрении.

Безопасность. Сеанс прерывается на любом признаке ограничения, аккаунт
уходит в паузу, приходит уведомление. Лайки и пробные подписки ограничены
суточными лимитами; подписки дополнительно имеют общий предел на аккаунт.
"""

import asyncio
import hashlib
import random
import re
import time
from urllib.parse import urljoin, urlsplit

from loguru import logger
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from playwright.sync_api import Error as PlaywrightError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.crypto import decrypt
from app.core.logging import db_log
from app.db.base import SessionMaker
from app.db.models import (
    Account,
    AccountStatus,
    Log,
    NotificationKind,
    Platform,
    Post,
    PostStatus,
    PublishVia,
    WarmupAction,
    WarmupKind,
)
from app.services import browser_priority, device_emulation, proxy_check
from app.services.notifications import notify
from app.services.publisher import Account as PublisherAccount
from app.services.publisher import ErrorKind, PublishError, SocialMediaPublisher, годная_сессия
from app.services.tiktok_publisher import TikTokPublisher

MODULE = "warmup"


class ПрерванныйПрогрев(Exception):
    """Сохранить уже сделанные действия, даже если браузер упал позднее."""

    def __init__(self, причина: Exception, действия: list[tuple]) -> None:
        self.причина = причина
        self.действия = действия
        super().__init__(str(причина))

# Куда идём греться. Две ленты, обе — сетка или поток со ссылками на посты:
# главная (значок «домик») и «Интересное» (значок «лупа»).
#
# Ленты рилсов (значок-хлопушка, /reels/) здесь намеренно нет. Она устроена
# иначе — одиночный плеер с бесконечной прокруткой, ссылок на посты в ней не
# отдаётся вовсе: проверено 10.09.2026, заход собрал ноль роликов. Ради неё
# пришлось бы вести второй способ обхода, а пользы сверх двух остальных она
# не даёт.
#
# Главная у аккаунта без подписок почти пуста — у narezushki нашлось два
# поста. Поэтому «Интересное» выпадает чаще: там контент есть всегда.
МАРШРУТЫ = ("/explore/", "/explore/", "/")

# Сообщения площадки об ограничении. Приходят на обычной странице, поэтому
# проверка по адресу их не ловит — взято из донора и дополнено.
ЗАПРЕТЫ = (
    "try again later",
    "попробуйте позже",
    "please wait a few",
    "подождите несколько",
    "we restrict certain activity",
    "action blocked",
    "действие заблокировано",
    "мы ограничиваем",
)

# Досмотр: короткий ролик смотрим целиком, длинный — сколько решит жребий.
СМОТРЕТЬ_МИН = 15.0
СМОТРЕТЬ_МАКС = 40.0
# Если длительность так и не прочиталась — смотрим случайное время. У донора
# здесь стояла константа в 25 секунд, и она же была у нас: в журнале это дало
# четыре ролика подряд с одинаковым числом. Разброс убирает узор.
СМОТРЕТЬ_ВСЛЕПУЮ_МИН = 18.0
СМОТРЕТЬ_ВСЛЕПУЮ_МАКС = 34.0

# Вероятности. Не доли «каждый пятый», а именно жребий на каждый ролик:
# равномерный узор виден в журнале площадки не хуже фиксированных номеров.
ШАНС_ЛАЙКА = 0.18
ШАНС_ПЕРЕСМОТРА = 0.2
ШАНС_ЗАХОДА = 0.65
ШАНС_ПОДПИСКИ_СНАЧАЛА = 0.15
ШАНС_ПОДПИСКИ_ПОЗЖЕ = 0.06
ПЕРВЫЕ_ДНИ_ПОДПИСОК = 7
ИМЯ_ПРОФИЛЯ = re.compile(r"[A-Za-z0-9._]{1,30}\Z")
НЕ_ПРОФИЛИ = {"explore", "reels", "reel", "p", "stories", "accounts", "direct"}
КНОПКИ_ПОДПИСКИ = {"follow", "follow back", "подписаться", "подписаться в ответ"}
КНОПКИ_ПОСЛЕ_ПОДПИСКИ = {
    "following", "requested", "подписки", "вы подписаны", "запрос отправлен"
}

ДЛИТЕЛЬНОСТЬ_JS = "() => { const v = document.querySelector('video'); return v ? v.duration : null; }"
ИГРАТЬ_JS = "() => { const v = document.querySelector('video'); if (v) { v.muted = true; v.play(); } }"
СНАЧАЛА_JS = "() => { const v = document.querySelector('video'); if (v) v.currentTime = 0; }"


# ── Журнал и лимиты ─────────────────────────────────────────────────────────


async def _уже_жаловались(session, account_id, message: str, часов: int = 24) -> bool:
    """Жаловались ли на то же самое за последние сутки.

    Прогрев просыпается каждые 17 минут, и аккаунт с мёртвой сессией теперь
    остаётся в работе — то есть одно и то же уведомление приходило бы
    десятками. Отдельного поля под это не заводим: журнал уже хранит и текст,
    и время, а строку прогрев пишет следом за этой проверкой.
    """
    с_какого = datetime.now(UTC) - timedelta(hours=часов)
    было = await session.scalar(
        select(Log.id)
        .where(
            Log.account_id == account_id,
            Log.module == MODULE,
            Log.message.like(f"%{message}%"),
            Log.timestamp >= с_какого,
        )
        .limit(1)
    )
    return было is not None


async def записать(
    session: AsyncSession,
    account_id,
    kind: WarmupKind,
    *,
    target: str = "",
    seconds: float = 0.0,
    details: str = "",
) -> None:
    session.add(
        WarmupAction(
            account_id=account_id,
            kind=kind,
            target=target[:500],
            seconds=seconds,
            details=details[:2000],
        )
    )


async def _счёт(
    session: AsyncSession, account_id, kind: WarmupKind, часов: float
) -> int:
    с_какого = datetime.now(UTC) - timedelta(hours=часов)
    return (
        await session.scalar(
            select(func.count())
            .select_from(WarmupAction)
            .where(
                WarmupAction.account_id == account_id,
                WarmupAction.kind == kind,
                WarmupAction.created_at >= с_какого,
            )
        )
        or 0
    )


async def план_подписки(
    session: AsyncSession, account: Account
) -> tuple[int, set[str], float]:
    """Разрешить максимум одну подписку за заход, не выходя за общий и суточный пределы."""
    if (
        account.status not in (AccountStatus.warming_up, AccountStatus.active)
        or account.platform is not Platform.instagram
        or account.publish_via is not PublishVia.browser
        or settings.warmup_follows_total <= 0
    ):
        return 0, set(), 0.0

    записи = list(
        (
            await session.execute(
                select(WarmupAction.target, WarmupAction.created_at).where(
                    WarmupAction.account_id == account.id,
                    WarmupAction.kind == WarmupKind.follow,
                )
            )
        ).all()
    )
    цели = {цель for цель, _ in записи}
    if len(записи) >= settings.warmup_follows_total:
        return 0, цели, 0.0

    сейчас = datetime.now(UTC)
    первая = min((дата for _, дата in записи), default=сейчас)
    первая = первая if первая.tzinfo else первая.replace(tzinfo=UTC)
    вначале = сейчас - первая < timedelta(days=ПЕРВЫЕ_ДНИ_ПОДПИСОК)
    предел_за_сутки = (
        settings.warmup_follows_early_daily
        if вначале
        else settings.warmup_follows_late_daily
    )
    за_сутки = sum(
        1
        for _, дата in записи
        if (дата if дата.tzinfo else дата.replace(tzinfo=UTC)) >= сейчас - timedelta(hours=24)
    )
    if за_сутки >= предел_за_сутки:
        return 0, цели, 0.0
    шанс = ШАНС_ПОДПИСКИ_СНАЧАЛА if вначале else ШАНС_ПОДПИСКИ_ПОЗЖЕ
    return 1, цели, шанс


def _ступени(строка: str) -> list[int]:
    значения = [ч.strip() for ч in строка.split(",")]
    return [int(з) for з in значения if з.isdigit()] or [0]


def день_прогрева(account: Account, сейчас: datetime | None = None) -> int:
    сейчас = сейчас or datetime.now(UTC)
    создан = account.created_at
    создан = создан if создан.tzinfo else создан.replace(tzinfo=UTC)
    return max(0, (сейчас - создан).days)


def лимит_лайков(account: Account, сейчас: datetime | None = None) -> int:
    """Сколько лайков аккаунту позволено за сутки."""
    if account.status is not AccountStatus.warming_up:
        return settings.warmup_likes_after
    ступени = _ступени(settings.warmup_likes_ramp)
    день = день_прогрева(account, сейчас)
    if день >= len(ступени):
        return settings.warmup_likes_after
    return ступени[день]


def тихий_час(account: Account, сейчас: datetime | None = None) -> bool:
    """Ночь по поясу аккаунта — заходить не надо.

    Пояс берём тот же, что у публикатора: аккаунт должен жить в одном
    часовом поясе всегда, иначе площадка видит человека, который спит в
    разное время суток.
    """
    пояс = account.timezone or device_emulation.timezone_for(str(account.id))
    сейчас = (сейчас or datetime.now(UTC)).astimezone(ZoneInfo(пояс))
    с, по = settings.warmup_quiet_from, settings.warmup_quiet_to
    if с == по:
        return False
    if с < по:
        return с <= сейчас.hour < по
    # Промежуток через полночь.
    return сейчас.hour >= с or сейчас.hour < по


def цель_сеансов(account: Account, сейчас: datetime | None = None) -> int:
    """Устойчивая случайная цель 4 или 5 заходов на локальный день аккаунта."""
    пояс = account.timezone or device_emulation.timezone_for(str(account.id))
    день = (сейчас or datetime.now(UTC)).astimezone(ZoneInfo(пояс)).date()
    if account.platform is Platform.tiktok:
        минимум = settings.tiktok_warmup_sessions_min
        максимум = settings.tiktok_warmup_sessions_max
    else:
        минимум = settings.instagram_warmup_sessions_min
        максимум = settings.instagram_warmup_sessions_max
    максимум = max(минимум, максимум)
    digest = hashlib.sha256(
        f"{account.platform.value}-warmup:{account.id}:{день}".encode()
    ).digest()
    return минимум + digest[0] % (максимум - минимум + 1)


async def пора_греть(session: AsyncSession, account: Account) -> bool:
    """Настал ли момент для очередного захода.

    Три условия: не ночь, не превышен суточный предел заходов и с прошлого
    прошло достаточно. Плюс жребий — иначе заходы шли бы ровно по будильнику
    и выдавали автоматику лучше любого отпечатка.
    """
    if not settings.warmup_activity_enabled:
        return False
    if account.status in (AccountStatus.banned, AccountStatus.shadow_banned, AccountStatus.paused):
        return False
    if not греем_аккаунт(account):
        return False
    if тихий_час(account):
        return False

    за_сутки = await _счёт(session, account.id, WarmupKind.session, 24)
    предел = цель_сеансов(account)
    if за_сутки >= предел:
        return False

    последний = await session.scalar(
        select(func.max(WarmupAction.created_at)).where(
            WarmupAction.account_id == account.id,
            WarmupAction.kind == WarmupKind.session,
        )
    )
    if последний is not None:
        последний = последний if последний.tzinfo else последний.replace(tzinfo=UTC)
        прошло = (datetime.now(UTC) - последний).total_seconds() / 3600
        if прошло < settings.warmup_gap_hours:
            return False

    # Планировщик просыпается часто; заход делаем не на каждом пробуждении.
    return random.random() < ШАНС_ЗАХОДА


async def сеансов_было(session: AsyncSession, account_id) -> int:
    return (
        await session.scalar(
            select(func.count())
            .select_from(WarmupAction)
            .where(
                WarmupAction.account_id == account_id,
                WarmupAction.kind == WarmupKind.session,
            )
        )
        or 0
    )


# Площадки, для которых заход прогрева написан. Пока одна: у TikTok нет ни
# ленты «Интересное» в том виде, ни разметки лайка, с которой мы работаем, —
# и заход там просто не делается.
#
# Список нужен в двух местах сразу, и держать его в одном — не украшательство.
# 21.09.2026 проверки разошлись: `пора_греть` для TikTok молча отвечала «не
# сейчас», а `готов_публиковать` требовала заходов, которых никто не делал.
# `Juliana.Kate3` из-за этого должен был трое суток числиться прогревающимся,
# не делая ничего, а его публикации — ездить по расписанию вперёд на 40 минут
# по кругу, пока срок не выйдет сам.
def греем_площадку(platform: Platform) -> bool:
    """Умеем ли мы прогревать эту площадку.

    Спрашиваем сам список заходов (`ПРОГРЕВЫ`, объявлен ниже вместе с ними), а
    не отдельный перечень площадок: второй список однажды разошёлся бы с
    первым, и мы получили бы ту же поломку, ради которой эта функция и
    заведена, — только наоборот.
    """
    return platform in ПРОГРЕВЫ


def греем_аккаунт(account: Account) -> bool:
    """Можем ли мы вообще размять этот аккаунт.

    Кроме площадки есть второе условие — способ доставки. Прогрев ходит по
    сохранённой сессии в нашем браузере, а у аккаунта ветки `api` её нет и не
    будет: он живёт в кабинете Postmypost, и публикует тоже он. Запускать ради
    такого браузер не с чем, а держать его публикации в ожидании заходов,
    которых не случится, — та же беда, что была у TikTok до того, как ему
    написали прогрев: аккаунт трое суток числился бы прогревающимся, ничего не
    делая.
    """
    return (греем_площадку(account.platform)
            and account.publish_via is PublishVia.browser
            and not account.vmos_pad_code)


async def готов_публиковать(session: AsyncSession, account: Account) -> bool:
    """Долгие заходы обеих площадок идут независимо от расписания постов."""
    # Телефонный заход сейчас реализован только для TikTok. InstagramPhone
    # не умеет warmup, поэтому требование vmos-сессий навсегда откладывало
    # Instagram Reels с сообщением «0 из 2 завершённых заходов».
    if account.publish_via is PublishVia.vmos and account.platform is Platform.tiktok:
        mobile_sessions = await session.scalar(
            select(func.count()).select_from(WarmupAction).where(
                WarmupAction.account_id == account.id,
                WarmupAction.kind == WarmupKind.session,
                WarmupAction.target.like("vmos:%"),
            )
        ) or 0
        return mobile_sessions >= settings.warmup_sessions_before_post
    return True


# ── Сам заход ───────────────────────────────────────────────────────────────


class Прогрев:
    """Один заход в браузере. Синхронный — как и публикатор."""

    def __init__(
        self,
        publisher: SocialMediaPublisher,
        лимит_подписок: int = 0,
        прежние_подписки: set[str] | None = None,
        шанс_подписки: float = 0.0,
    ) -> None:
        self.p = publisher
        self.log = publisher.log
        self.действия: list[tuple[WarmupKind, str, float, str]] = []
        self.лимит_подписок = лимит_подписок
        self.прежние_подписки = прежние_подписки or set()
        self.шанс_подписки = шанс_подписки

    # -- защита --

    def _запрет(self) -> str | None:
        """Признак ограничения: по адресу и по тексту страницы."""
        адрес = (self.p.page.url or "").lower()
        for путь in ("/challenge", "/suspended", "/accounts/login"):
            if путь in адрес:
                return f"адрес {адрес}"
        try:
            текст = (self.p.page.inner_text("body", timeout=4_000) or "").lower()
        except PlaywrightError:
            return None
        for маркер in ЗАПРЕТЫ:
            if маркер in текст:
                return f"текст «{маркер}»"
        return None

    def _проверить(self, где: str) -> None:
        причина = self._запрет()
        if причина:
            raise PublishError(
                ErrorKind.challenge,
                f"Прогрев остановлен на шаге «{где}»: {причина}",
            )

    def _пауза(self, мин: float = 3.0, макс: float = 12.0) -> None:
        до = time.monotonic() + random.uniform(мин, макс)
        while time.monotonic() < до and not browser_priority.posting_requested():
            time.sleep(max(0.0, min(2.0, до - time.monotonic())))

    # -- шаги --

    def _листать(self, секунд: float) -> None:
        """Скролл без действий. Живой человек листает и ничего не жмёт."""
        до = time.monotonic() + секунд
        while time.monotonic() < до and not browser_priority.posting_requested():
            try:
                self.p.page.mouse.wheel(0, random.randint(350, 900))
            except PlaywrightError:
                return
            time.sleep(random.uniform(0.8, 2.4))

    def _ссылки_роликов(self, сколько: int) -> list[str]:
        """Собрать ссылки на посты с текущей ленты, подгружая по мере надобности.

        Обе ленты подгружаются на прокрутке: сразу после открытия в разметке
        лежит первый экран, и без листания находится три-четыре ссылки вместо
        десятка. Листаем, пока не наберём нужное или пока лента не перестанет
        прибавлять, — и листание тут не уловка ради ссылок, а ровно то, что
        делает человек.
        """
        собрано: list[str] = []
        без_прибавки = 0
        for _ in range(12):
            if browser_priority.posting_requested():
                break
            try:
                найдено = self.p.page.eval_on_selector_all(
                    "a[href*='/reel/'], a[href*='/p/']",
                    "узлы => узлы.map(у => у.getAttribute('href')).filter(Boolean)",
                )
            except PlaywrightError:
                break

            было = len(собрано)
            собрано = list(dict.fromkeys(собрано + найдено))
            if len(собрано) >= сколько * 3:
                break
            без_прибавки = без_прибавки + 1 if len(собрано) == было else 0
            if без_прибавки >= 2:
                # Лента кончилась: у аккаунта без подписок главная короткая.
                break

            try:
                self.p.page.mouse.wheel(0, random.randint(600, 1400))
            except PlaywrightError:
                break
            time.sleep(random.uniform(1.2, 3.0))

        # Порядок перемешиваем: брать всегда первые — тот же машинный узор,
        # что фиксированные номера лайков у донора.
        random.shuffle(собрано)
        return собрано[:сколько]

    def _досмотреть(self, ссылка: str, максимум_секунд: float | None = None) -> float:
        """Открыть ролик и посмотреть его столько, сколько смотрел бы человек."""
        if browser_priority.posting_requested() or (
            максимум_секунд is not None and максимум_секунд <= 0
        ):
            return 0.0
        конец = time.monotonic() + максимум_секунд if максимум_секунд is not None else None
        адрес = ссылка if ссылка.startswith("http") else f"{self.p.base_url}{ссылка}"
        self.p.page.goto(адрес, wait_until="domcontentloaded", timeout=20_000)
        if browser_priority.posting_requested():
            return 0.0
        self._пауза(2.0, 4.0)
        if browser_priority.posting_requested():
            return 0.0
        self._проверить("открытие ролика")

        # Ждём, пока плеер сообщит длительность. Через прокси ролик грузится
        # дольше, и прежних восьми попыток по 0.7с (около шести секунд) не
        # хватало: 10.09.2026 четыре ролика из пяти в журнале получили ровно
        # по 25 секунд — запасное значение вместо настоящего.
        длительность = None
        предел = time.monotonic() + 15.0
        while time.monotonic() < предел and not browser_priority.posting_requested():
            try:
                значение = self.p.page.evaluate(ДЛИТЕЛЬНОСТЬ_JS)
            except PlaywrightError:
                значение = None
            # У прямых эфиров и незагруженных роликов длительность приходит
            # бесконечностью — принимать её нельзя.
            if значение and значение > 0 and значение != float("inf"):
                длительность = float(значение)
                break
            time.sleep(0.6)

        цель = random.uniform(СМОТРЕТЬ_МИН, СМОТРЕТЬ_МАКС)
        # Не дождались — смотрим случайное время, а не константу. Ровные
        # одинаковые числа подряд в журнале площадки заметны не хуже
        # фиксированных номеров лайков.
        сколько = (
            min(длительность, цель)
            if длительность
            else random.uniform(СМОТРЕТЬ_ВСЛЕПУЮ_МИН, СМОТРЕТЬ_ВСЛЕПУЮ_МАКС)
        )
        if конец is not None:
            сколько = min(сколько, max(0.0, конец - time.monotonic()))
        if browser_priority.posting_requested():
            return 0.0
        try:
            self.p.page.evaluate(ИГРАТЬ_JS)
        except PlaywrightError:
            pass

        # Ждём порциями: запрет надо поймать в момент появления, а не после.
        прошло = 0.0
        while прошло < сколько and not browser_priority.posting_requested():
            шаг = min(3.0, сколько - прошло)
            time.sleep(шаг)
            прошло += шаг
            if browser_priority.posting_requested():
                break
            self._проверить("просмотр")

        # Иногда пересматриваем — так делают, когда ролик зацепил.
        if (
            not browser_priority.posting_requested()
            and длительность and длительность < 20
            and random.random() < ШАНС_ПЕРЕСМОТРА
        ):
            try:
                self.p.page.evaluate(СНАЧАЛА_JS)
                self.p.page.evaluate(ИГРАТЬ_JS)
            except PlaywrightError:
                pass
            повтор = min(длительность, random.uniform(5.0, 15.0))
            if конец is not None:
                повтор = min(повтор, max(0.0, конец - time.monotonic()))
            до = time.monotonic() + повтор
            while time.monotonic() < до and not browser_priority.posting_requested():
                шаг = max(0.0, min(2.0, до - time.monotonic()))
                time.sleep(шаг)
                прошло += шаг
            if not browser_priority.posting_requested():
                self._проверить("пересмотр")

        if прошло:
            self.действия.append((WarmupKind.watch, адрес, прошло, ""))
        return прошло

    def _лайкнуть(self, адрес: str) -> bool:
        """Поставить лайк текущему ролику. Единственное действие над чужим."""
        if browser_priority.posting_requested():
            return False
        for селектор in self.p._paths("engage", "like"):
            try:
                кнопка = self.p.page.locator(селектор).first
                if not кнопка.is_visible(timeout=1_500):
                    continue
                кнопка.click(timeout=8_000)
            except PlaywrightError:
                continue
            self._пауза(1.5, 4.0)
            self._проверить("лайк")
            self.действия.append((WarmupKind.like, адрес, 0.0, ""))
            self.log.info(f"{self.p.account.login}: лайк на {адрес}")
            return True
        return False

    def _автор_ролика(self) -> str | None:
        """Сверить автора из канонического URL с открытым роликом."""
        try:
            канонический = self.p.page.locator("meta[property='og:url']").first.get_attribute(
                "content", timeout=2_000
            )
        except PlaywrightError:
            канонический = None
        if канонический:
            путь = urlsplit(канонический)
            части = путь.path.strip("/").split("/")
            текущие = urlsplit(self.p.page.url).path.strip("/").split("/")
            if (
                путь.netloc == urlsplit(self.p.base_url).netloc
                and len(части) == 3
                and части[1] in {"reel", "p"}
                and len(текущие) >= 2
                and текущие[-2] in {"reel", "p"}
                and части[-1] == текущие[-1]
                and ИМЯ_ПРОФИЛЯ.fullmatch(части[0])
                and части[0].lower() != self.p.account.login.lower()
            ):
                return f"{self.p.base_url}/{части[0]}/"
            # Метаданные есть, но относятся к другому ролику: не угадываем.
            return None

        # Запасной путь для страницы без OpenGraph: ссылка с именем автора
        # должна находиться в шапке поста, а не в комментариях или рекомендациях.
        for селектор in ("article header a[href]",):
            try:
                ссылки = self.p.page.eval_on_selector_all(
                    селектор,
                    "узлы => узлы.map(у => ({href: у.getAttribute('href'), text: (у.innerText || '').trim()}))",
                )
            except PlaywrightError:
                continue
            for ссылка in ссылки:
                адрес = urljoin(f"{self.p.base_url}/", ссылка.get("href") or "")
                путь = urlsplit(адрес)
                имя = путь.path.strip("/")
                if (
                    путь.netloc != urlsplit(self.p.base_url).netloc
                    or not ИМЯ_ПРОФИЛЯ.fullmatch(имя)
                    or имя.lower() in НЕ_ПРОФИЛИ
                    or имя.lower() == self.p.account.login.lower()
                    or (ссылка.get("text") or "").strip().lower() != имя.lower()
                ):
                    continue
                return f"{self.p.base_url}/{имя}/"
        return None

    def _подписаться_на_автора(self, адрес: str) -> bool:
        if browser_priority.posting_requested():
            return False
        self.p.page.goto(адрес, wait_until="domcontentloaded", timeout=20_000)
        if browser_priority.posting_requested():
            return False
        self._пауза(1.5, 3.0)
        if browser_priority.posting_requested():
            return False
        self._проверить("профиль автора")
        try:
            кнопки = self.p.page.locator("main header button, main header [role='button']")
            for кнопка in кнопки.all():
                if browser_priority.posting_requested():
                    return False
                if not кнопка.is_visible(timeout=1_500):
                    continue
                надпись = кнопка.inner_text(timeout=1_500).strip().lower()
                if надпись not in КНОПКИ_ПОДПИСКИ:
                    continue
                кнопка.click(timeout=8_000)
                # Ответ площадки может зависнуть после принятого клика. Такой
                # клик тоже расходует лимит: иначе следующий заход повторит его.
                номер = len(self.действия)
                self.действия.append((WarmupKind.follow, адрес, 0.0, "clicked"))
                self._пауза(1.5, 3.0)
                self._проверить("подписка")
                состояние = кнопка.inner_text(timeout=2_000).strip().lower()
                if состояние not in КНОПКИ_ПОСЛЕ_ПОДПИСКИ:
                    return False
                self.действия[номер] = (WarmupKind.follow, адрес, 0.0, "confirmed")
                self.прежние_подписки.add(адрес)
                self.log.info(f"{self.p.account.login}: подписка на {адрес}")
                return True
        except PlaywrightError:
            return False
        return False

    def провести(self, лимит_лайков: int) -> dict:
        """Заход целиком. Возвращает сводку."""
        маршрут = random.choice(МАРШРУТЫ)
        размер_порции = random.randint(
            settings.warmup_watch_min, max(settings.warmup_watch_min, settings.warmup_watch_max)
        )
        цель_секунд = random.uniform(
            settings.instagram_warmup_minutes_min * 60,
            max(settings.instagram_warmup_minutes_min, settings.instagram_warmup_minutes_max) * 60,
        )
        начало = time.monotonic()
        self.log.info(
            f"{self.p.account.login}: прогрев Instagram — {цель_секунд / 60:.0f} мин, "
            f"лайков не больше {лимит_лайков}"
        )
        просмотрено = лайков = подписок = 0
        кандидаты: list[str] = []
        секунд = 0.0
        увидено: set[str] = set()
        пустых_раундов = 0
        while time.monotonic() - начало < цель_секунд:
            if browser_priority.posting_requested():
                break
            self.p.page.goto(
                f"{self.p.base_url}{маршрут}", wait_until="domcontentloaded", timeout=20_000
            )
            if browser_priority.posting_requested():
                break
            self.p._dismiss_dialogs()
            self._проверить("открытие ленты")

            # Листаем перед открытием роликов; после каждой порции возвращаемся
            # к ленте за новыми ссылками, пока не истечёт время захода.
            осталось = цель_секунд - (time.monotonic() - начало)
            self._листать(min(random.uniform(15.0, 45.0), max(0.0, осталось)))
            if browser_priority.posting_requested():
                break
            self._проверить("листание ленты")
            ссылки = [
                ссылка for ссылка in self._ссылки_роликов(размер_порции)
                if ссылка not in увидено
            ]
            if browser_priority.posting_requested():
                break
            if not ссылки:
                пустых_раундов += 1
                if пустых_раундов >= 3:
                    self.log.info(f"{self.p.account.login}: в лентах больше нет новых роликов")
                    break
                маршрут = "/" if маршрут == "/explore/" else "/explore/"
                continue
            пустых_раундов = 0

            for ссылка in ссылки:
                if browser_priority.posting_requested():
                    break
                осталось = цель_секунд - (time.monotonic() - начало)
                if осталось <= 0:
                    break
                увидено.add(ссылка)
                просмотр = self._досмотреть(ссылка, осталось)
                if просмотр:
                    секунд += просмотр
                    просмотрено += 1
                if browser_priority.posting_requested():
                    break
                if лайков < лимит_лайков and random.random() < ШАНС_ЛАЙКА:
                    if self._лайкнуть(ссылка):
                        лайков += 1
                if browser_priority.posting_requested():
                    break
                if self.лимит_подписок and random.random() < self.шанс_подписки:
                    автор = self._автор_ролика()
                    if автор and автор not in self.прежние_подписки:
                        кандидаты.append(автор)
                осталось = цель_секунд - (time.monotonic() - начало)
                if осталось > 0:
                    self._пауза(0.0, min(12.0, осталось))
            маршрут = random.choice(МАРШРУТЫ)

        # Подписка — последнее действие сеанса: если позже сломается просмотр
        # другого ролика, уже выполненная подписка не потеряется из журнала.
        if not browser_priority.posting_requested() and кандидаты and self.лимит_подписок:
            подписок = int(self._подписаться_на_автора(random.choice(кандидаты)))

        return {
            "маршрут": маршрут,
            "просмотрено": просмотрено,
            "лайков": лайков,
            "подписок": подписок,
            "секунд": round(секунд),
            "длительность_захода": round(time.monotonic() - начало),
            "вытеснен": browser_priority.posting_requested(),
        }


class ПрогревTikTok(Прогрев):
    """Заход по ленте TikTok.

    Отличие от инстаграмного одно, но определяющее: лента здесь не список
    ссылок, а **вертикальный пейджер**. Ролик начинает играть сам, а к
    следующему переходят кнопкой «дальше» — открывать каждый по адресу, как в
    Instagram, тут не по чему. Разметка снята с живой страницы 21.09.2026:
    `video` — плеер, `[data-e2e='feed-navigation-next']` — переход,
    Лайки и подписки в этом сценарии не выполняются.

    Всё остальное — досмотр по длительности, проверка запрета
    перед каждым шагом, паузы — унаследовано без изменений: это про поведение,
    а не про разметку.
    """

    def _следующий(self) -> bool:
        if browser_priority.posting_requested():
            return False
        for селектор in self.p._paths("warmup", "next"):
            try:
                кнопка = self.p.page.locator(селектор).first
                if not кнопка.is_visible(timeout=2_000):
                    continue
                кнопка.click(timeout=8_000)
                return True
            except PlaywrightError:
                continue
        return False

    def _смотреть_текущий(self, максимум_секунд: float) -> float:
        """Досмотреть ролик, который сейчас в ленте. Никуда не переходим."""
        if browser_priority.posting_requested() or максимум_секунд <= 0:
            return 0.0
        self._проверить("просмотр ролика")

        длительность = None
        предел = time.monotonic() + 10.0
        while time.monotonic() < предел:
            if browser_priority.posting_requested():
                return 0.0
            try:
                значение = self.p.page.evaluate(ДЛИТЕЛЬНОСТЬ_JS)
            except PlaywrightError:
                значение = None
            if значение and значение > 0 and значение != float("inf"):
                длительность = float(значение)
                break
            time.sleep(0.6)

        цель = random.uniform(СМОТРЕТЬ_МИН, СМОТРЕТЬ_МАКС)
        сколько = (
            min(длительность, цель)
            if длительность
            else random.uniform(СМОТРЕТЬ_ВСЛЕПУЮ_МИН, СМОТРЕТЬ_ВСЛЕПУЮ_МАКС)
        )
        сколько = min(сколько, максимум_секунд)
        прошло = 0.0
        while прошло < сколько and not browser_priority.posting_requested():
            if browser_priority.posting_requested():
                break
            шаг = min(4.0, сколько - прошло)
            time.sleep(шаг)
            прошло += шаг
            self._проверить("просмотр ролика")
        if прошло:
            self.действия.append((WarmupKind.watch, self.p.page.url, прошло, ""))
        return прошло

    def провести(self, лимит_лайков: int) -> dict:
        лента = self.p.selectors["warmup"]["feed"]
        цель_секунд = random.uniform(
            settings.tiktok_warmup_minutes_min * 60,
            max(settings.tiktok_warmup_minutes_min, settings.tiktok_warmup_minutes_max) * 60,
        )

        if browser_priority.posting_requested():
            return {"маршрут": "foryou", "просмотрено": 0, "лайков": 0,
                    "секунд": 0, "длительность_захода": 0, "вытеснен": True}
        self.p.page.goto(лента, wait_until="domcontentloaded", timeout=20_000)
        self.p._dismiss_dialogs()
        self._проверить("открытие ленты")
        self.log.info(f"{self.p.account.login}: прогрев TikTok — "
                      f"{цель_секунд / 60:.0f} мин в ленте без лайков и подписок")
        # Первый ролик начинает играть сам — дадим ему время, как дал бы человек.
        self._пауза(2.0, 5.0)

        просмотрено = лайков = 0
        секунд = 0.0
        начало = time.monotonic()
        вытеснен = False
        while time.monotonic() - начало < цель_секунд:
            if browser_priority.posting_requested():
                вытеснен = True
                break
            осталось = цель_секунд - (time.monotonic() - начало)
            просмотр = self._смотреть_текущий(осталось)
            if просмотр:
                секунд += просмотр
                просмотрено += 1
            if browser_priority.posting_requested():
                вытеснен = True
                break
            осталось = цель_секунд - (time.monotonic() - начало)
            if осталось <= 0:
                break
            self._пауза(min(3.0, осталось), min(12.0, осталось))
            if browser_priority.posting_requested():
                вытеснен = True
                break
            if time.monotonic() - начало >= цель_секунд:
                break
            if not self._следующий():
                if browser_priority.posting_requested():
                    вытеснен = True
                    break
                # Кнопки нет — дальше листать нечем. Не ошибка: лента кончилась
                # или разметка сменилась, а просмотренное уже засчитано.
                self.log.info(f"{self.p.account.login}: лента кончилась на {просмотрено}-м ролике")
                break

        return {
            "маршрут": "foryou",
            "просмотрено": просмотрено,
            "лайков": лайков,
            "секунд": round(секунд),
            "длительность_захода": round(time.monotonic() - начало),
            "вытеснен": вытеснен,
        }


# Заход прогрева на каждую площадку. Тот же приём, что `ПУБЛИКАТОРЫ` в
# `posting.py`: список площадок, которые мы умеем греть, и есть `ГРЕЕМ`.
ПРОГРЕВЫ: dict[Platform, type[Прогрев]] = {
    Platform.instagram: Прогрев,
    Platform.tiktok: ПрогревTikTok,
}

ПУБЛИКАТОРЫ_ПРОГРЕВА = {
    Platform.instagram: SocialMediaPublisher,
    Platform.tiktok: TikTokPublisher,
}


def _провести_sync(
    creds: PublisherAccount,
    лимит: int,
    platform: Platform = Platform.instagram,
    лимит_подписок: int = 0,
    прежние_подписки: set[str] | None = None,
    шанс_подписки: float = 0.0,
) -> tuple[dict, dict, list]:
    публикатор = ПУБЛИКАТОРЫ_ПРОГРЕВА.get(platform, SocialMediaPublisher)
    вид = ПРОГРЕВЫ.get(platform, Прогрев)
    прерван = {
        "маршрут": "foryou" if platform is Platform.tiktok else "прерван",
        "просмотрено": 0,
        "лайков": 0,
        "секунд": 0,
        "длительность_захода": 0,
        "вытеснен": True,
    }
    with публикатор(creds) as publisher:
        if browser_priority.posting_requested():
            return прерван, {}, []
        publisher.page.set_default_navigation_timeout(20_000)
        # Именно `resume_session`, а не `login`: прогрев не вводит пароль.
        # Подробности — в докстроке метода.
        publisher.resume_session()
        if browser_priority.posting_requested():
            return прерван, {}, []
        прогрев = (
            вид(publisher, лимит_подписок, прежние_подписки, шанс_подписки)
            if platform is Platform.instagram
            else вид(publisher)
        )
        try:
            сводка = прогрев.провести(лимит)
            состояние = publisher.session_state()
        except Exception as e:
            raise ПрерванныйПрогрев(e, list(прогрев.действия)) from e
        return сводка, состояние, прогрев.действия


async def провести_сеанс(account_id) -> dict | None:
    """Один заход прогрева. Всё общение с базой — здесь, браузер — в потоке."""
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        if account is None:
            return None
        # Прогрев открывает браузер купленному аккаунту первым: проверка ходит
        # только по активным, а он первые сутки на прогреве. Пояс, выясненный
        # позже, опоздал бы к тому моменту, когда аккаунт особенно разглядывают.
        await proxy_check.выяснить_пояс(session, account)
        creds = PublisherAccount(
            id=str(account.id),
            login=account.login,
            password=decrypt(account.password_encrypted),
            totp_secret=decrypt(account.totp_secret_encrypted or "") or None,
            proxy=account.proxy,
            timezone=account.timezone,
            session_data=account.session_data,
        )
        if account.platform is Platform.tiktok:
            лимит = лимит_подписок = 0
            прежние_подписки, шанс_подписки = set(), 0.0
        else:
            лимит = max(0, лимит_лайков(account) - await _счёт(session, account.id, WarmupKind.like, 24))
            лимит_подписок, прежние_подписки, шанс_подписки = await план_подписки(
                session, account
            )
        логин, user_id = account.login, account.user_id
        площадка = account.platform

    if browser_priority.posting_requested():
        return None
    try:
        сводка, состояние, действия = await asyncio.to_thread(
            _провести_sync,
            creds,
            лимит,
            площадка,
            лимит_подписок,
            прежние_подписки,
            шанс_подписки,
        )
    except Exception as raw:  # noqa: BLE001 — фоновая задача не должна падать наружу
        # Playwright бросает свои исключения (`net::ERR_...`), и раньше они
        # летели мимо этого обработчика прямо в планировщик: аккаунт оставался
        # нетронутым, в журнале не появлялось ни строки, и заход повторялся
        # каждые 17 минут. Приводим всё к одному виду.
        выполнено = raw.действия if isinstance(raw, ПрерванныйПрогрев) else []
        причина = raw.причина if isinstance(raw, ПрерванныйПрогрев) else raw
        e = (
            причина
            if isinstance(причина, PublishError)
            else PublishError(ErrorKind.unknown, str(причина))
        )
        async with SessionMaker() as session:
            for вид, цель, секунды, подробности in выполнено:
                await записать(
                    session, account_id, вид, target=цель,
                    seconds=секунды, details=подробности,
                )
            await записать(
                session, account_id, WarmupKind.blocked, details=e.message
            )
            account = await session.get(Account, account_id)
            if account is not None and e.kind is ErrorKind.challenge:
                # Чекпоинт держит площадка: пока человек его не пройдёт, туда
                # нельзя ни прогревом, ни публикацией. Это настоящая пауза.
                account.status = AccountStatus.paused
                await notify(
                    session,
                    user_id,
                    NotificationKind.warning,
                    "Прогрев остановлен",
                    f"{логин}: {e.message}",
                    account_id=account_id,
                    telegram=True,
                )
            elif account is not None and e.kind is ErrorKind.auth:
                # Мёртвая сессия паузу больше не ставит. Прогрев ходит ТОЛЬКО
                # по сохранённой сессии — пароля у него нет намеренно, — и его
                # «сессии нет» отвечает про прогрев, а не про аккаунт: у
                # публикации свой вход, паролем. 15.09.2026 прогрев снял
                # `narezushki` с линии в 10:11, а в 10:20 публикатор вошёл и
                # дошёл до загрузки файла.
                #
                # Опасение, ради которого пауза тут стояла, отпало вместе с
                # переходом на `resume_session`: в страницу входа прогрев
                # больше не стучится, он просто не находит куку и уходит.
                # Значит повтор через 17 минут ничего не жжёт.
                if not await _уже_жаловались(session, account_id, e.message):
                    await notify(
                        session,
                        user_id,
                        NotificationKind.warning,
                        "Прогрев пропущен",
                        f"{логин}: {e.message}. Аккаунт оставлен в работе.",
                        account_id=account_id,
                        telegram=True,
                    )
            await db_log(
                session,
                "WARNING",
                MODULE,
                f"Прогрев {логин}: {e.message}",
                account_id=account_id,
            )
            await session.commit()
        return None

    async with SessionMaker() as session:
        for вид, цель, секунды, подробности in действия:
            await записать(
                session, account_id, вид, target=цель, seconds=секунды, details=подробности
            )
        if not сводка.get("вытеснен"):
            await записать(
                session,
                account_id,
                WarmupKind.session,
                target=сводка["маршрут"],
                seconds=сводка.get("длительность_захода", сводка["секунд"]),
                details=(
                    f"роликов {сводка['просмотрено']}, лайков {сводка['лайков']}, "
                    f"подписок {сводка.get('подписок', 0)}, "
                    f"просмотров {сводка['секунд']}с"
                ),
            )
        account = await session.get(Account, account_id)
        if account is not None and состояние:
            # Только годный снимок — см. `годная_сессия`.
            if годная_сессия(состояние):
                account.session_data = состояние
        await db_log(
            session,
            "INFO",
            MODULE,
            f"Прогрев {логин}: {сводка['маршрут']}, роликов {сводка['просмотрено']}, "
            f"лайков {сводка['лайков']}, подписок {сводка.get('подписок', 0)}, "
            f"просмотров {сводка['секунд']}с, "
            f"заход {сводка.get('длительность_захода', сводка['секунд'])}с"
            + (", прерван ради публикации" if сводка.get("вытеснен") else ""),
        )
        await session.commit()
    return сводка


async def scan_accounts() -> int:
    """Задание планировщика: пройтись по аккаунтам и погреть, кому пора."""
    if not settings.warmup_activity_enabled:
        return 0
    if browser_priority.posting_requested():
        return 0
    async with SessionMaker() as session:
        # Заход любой площадки может занять до 15 минут. Не начинаем его перед
        # ближайшей публикацией; если пост появился позже, он вытеснит прогрев.
        if settings.posting_enabled:
            сейчас = datetime.now(UTC)
            публикация_идёт = await session.scalar(
                select(Post.id).where(Post.status == PostStatus.publishing).limit(1)
            )
            публикация_скоро = await session.scalar(
                select(Post.id).where(
                    Post.status == PostStatus.scheduled,
                    Post.scheduled_time > сейчас,
                    Post.scheduled_time <= сейчас + timedelta(minutes=20),
                ).limit(1)
            )
            if публикация_идёт is not None or публикация_скоро is not None:
                return 0
        # Площадки берём из списка заходов, а не перечисляем здесь: это было
        # третье место, где площадка стояла отдельно от всех прочих, и оно
        # пережило сведение остальных двух к `ПРОГРЕВЫ`. Итог 21.09.2026:
        # заход для TikTok написан, `греем_площадку` отвечает «да», публикация
        # честно ждёт заходов — а обход до TikTok-аккаунтов не доходил вовсе,
        # и ждать было нечего.
        #
        # Активные берём наравне с прогревающимися намеренно. Аккаунт, который
        # после прогрева только публикует и больше ничем не занят, выглядит
        # ботом яснее любого отпечатка: живой человек и дальше смотрит ленту.
        аккаунты = list(
            await session.scalars(
                select(Account).where(
                    Account.platform.in_(list(ПРОГРЕВЫ)),
                    Account.status.in_(
                        [AccountStatus.warming_up, AccountStatus.active]
                    ),
                )
            )
        )
        кандидаты = [a.id for a in аккаунты if await пора_греть(session, a)]

    # Браузер один на процесс, поэтому за круг греем не больше одного
    # аккаунта: иначе задания встанут в очередь за замком и расписание
    # публикаций поедет.
    if not кандидаты:
        return 0

    # Последний рубеж: наружу из задания планировщика не должно вылетать
    # ничего. `провести_сеанс` и сам ловит всё, но он ходит в базу — а падение
    # соединения оставило бы джобу без обработчика, и APScheduler писал бы
    # трассировку каждые 17 минут вместо внятной записи в журнале.
    try:
        await провести_сеанс(random.choice(кандидаты))
    except Exception as e:  # noqa: BLE001 — фоновая задача не должна падать наружу
        logger.bind(module=MODULE).error(f"Обход прогрева сорвался: {e}")
        return 0
    return 1
