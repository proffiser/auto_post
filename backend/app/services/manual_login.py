"""Ручной вход в аккаунт: человек входит сам, сервис забирает сессию.

**Зачем.** Автоматический вход возможен не всегда. Страница `/accounts/login/`
с датацентрового адреса отвечает 429, сохранённая сессия однажды перестаёт
приниматься, площадка просит подтверждение — 12.09.2026 на этом встали 17
публикаций подряд. Во всех таких случаях дальше нужен человек.

**Где открывается браузер.** На сервере, в контейнере `poster`, на
виртуальном экране — человек смотрит его через VNC прямо в интерфейсе. Иначе
не выходит: сайт открыт в браузере пользователя, а запустить окно у него на
машине веб-страница не может.

**Прокси обязателен.** Вход идёт через тот же адрес, с которого потом
публикуем: сессия, полученная с другого IP, живёт недолго — на этом мы уже
теряли сессии при ротации прокси (05–09.09.2026).

**Замок браузера общий.** Ручной сеанс занимает то же место, что публикация и
прогрев: два Chromium в одном процессе съедают память. Поэтому сеанс ограничен
по времени и закрывается сам — иначе забытая вкладка остановила бы весь постинг.
"""

import asyncio
import os
import secrets
import shutil
import socket
import subprocess
import time
from datetime import UTC, datetime, timedelta

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import decrypt
from app.core.logging import db_log
from app.db.base import SessionMaker
from app.db.models import (
    Account,
    AccountStatus,
    Platform,
    ManualLogin,
    ManualLoginStatus,
    NotificationKind,
)
from app.services.notifications import notify
from app.services.publisher import Account as PublisherAccount
from app.services.publisher import ОтмененоПользователем, SocialMediaPublisher
from app.services.tiktok_publisher import TikTokPublisher

MODULE = "manual_login"

# Сколько сеанс ждёт человека. Меньше — не успеть ввести код из почты;
# больше — слишком долго держать общий замок браузера занятым.
СРОК_МИН = 15
# Номер X-дисплея и порт VNC. Одна пара на процесс: сеанс всё равно один,
# его ограничивает тот же замок браузера.
ЭКРАН = ":99"
ПОРТ_VNC = 5900
РАЗМЕР_ЭКРАНА = "1280x900x24"

ЖИВЫЕ = (ManualLoginStatus.requested, ManualLoginStatus.running, ManualLoginStatus.ready)


class ManualLoginError(RuntimeError):
    """Сеанс не удалось поднять. Текст показывается человеку."""


# ── Заявка ──────────────────────────────────────────────────────────────────


async def запросить(session: AsyncSession, account: Account, user_id) -> ManualLogin:
    """Записать заявку на ручной вход. Браузер поднимет воркер.

    Прежние незавершённые заявки этого аккаунта закрываем: два сеанса на один
    аккаунт означали бы два браузера с одним профилем, а профиль не рассчитан
    на параллельную запись.
    """
    старые = list(
        await session.scalars(
            select(ManualLogin).where(
                ManualLogin.account_id == account.id,
                ManualLogin.status.in_(ЖИВЫЕ),
            )
        )
    )
    for старая in старые:
        старая.status = ManualLoginStatus.expired
        старая.message = "Заменена новой заявкой"
        старая.finished_at = datetime.now(UTC)

    заявка = ManualLogin(
        account_id=account.id,
        user_id=user_id,
        status=ManualLoginStatus.requested,
        expires_at=datetime.now(UTC) + timedelta(minutes=СРОК_МИН),
    )
    session.add(заявка)
    await db_log(
        session, "INFO", MODULE,
        f"Запрошен ручной вход: {account.login}", account_id=account.id,
    )
    await session.commit()
    return заявка


async def текущая(session: AsyncSession, account_id) -> ManualLogin | None:
    """Живая заявка аккаунта, если есть."""
    return await session.scalar(
        select(ManualLogin)
        .where(ManualLogin.account_id == account_id, ManualLogin.status.in_(ЖИВЫЕ))
        .order_by(ManualLogin.id.desc())
        .limit(1)
    )


async def отменить(session: AsyncSession, заявка: ManualLogin) -> None:
    заявка.status = ManualLoginStatus.expired
    заявка.message = "Отменено пользователем"
    заявка.finished_at = datetime.now(UTC)
    await session.commit()


# ── Виртуальный экран и VNC ─────────────────────────────────────────────────


def _есть(команда: str) -> bool:
    return shutil.which(команда) is not None


def _порт_свободен(порт: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", порт)) != 0


class Экран:
    """Xvfb на время сеанса.

    Виртуальный экран, а не настоящий: в контейнере дисплея нет вовсе, а
    Chromium в видимом режиме без него не стартует.
    """

    def __init__(self, номер: str = ЭКРАН, размер: str = РАЗМЕР_ЭКРАНА) -> None:
        self.номер = номер
        self.размер = размер
        self._процесс: subprocess.Popen | None = None

    def __enter__(self) -> "Экран":
        if not _есть("Xvfb"):
            raise ManualLoginError(
                "На сервере нет Xvfb — ручной вход недоступен. "
                "Пересоберите образ бэкенда."
            )
        # `-nolisten tcp` — экран доступен только этому контейнеру.
        self._процесс = subprocess.Popen(
            ["Xvfb", self.номер, "-screen", "0", self.размер, "-nolisten", "tcp"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(1.5)
        if self._процесс.poll() is not None:
            raise ManualLoginError("Виртуальный экран не запустился")
        return self

    def __exit__(self, *_) -> None:
        _погасить(self._процесс)


class ВНС:
    """x11vnc поверх экрана, с одноразовым паролем.

    Пароль свой у каждого сеанса и нигде не хранится дольше него. Наружу порт
    не публикуется: до него дотягивается только сеть compose, а интерфейс
    ходит через наш же прокси с проверкой входа.
    """

    def __init__(self, экран: str, порт: int, пароль: str) -> None:
        self.экран = экран
        self.порт = порт
        self.пароль = пароль
        self._процесс: subprocess.Popen | None = None
        self._файл_пароля: str | None = None

    def __enter__(self) -> "ВНС":
        if not _есть("x11vnc"):
            raise ManualLoginError(
                "На сервере нет x11vnc — ручной вход недоступен. "
                "Пересоберите образ бэкенда."
            )
        if not _порт_свободен(self.порт):
            raise ManualLoginError(f"Порт {self.порт} занят — сеанс уже идёт?")

        self._файл_пароля = f"/tmp/vncpass-{secrets.token_hex(4)}"
        subprocess.run(
            ["x11vnc", "-storepasswd", self.пароль, self._файл_пароля],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self._процесс = subprocess.Popen(
            [
                "x11vnc", "-display", self.экран, "-rfbport", str(self.порт),
                "-rfbauth", self._файл_пароля,
                # `-forever` — не выходить после отключения: человек может
                # переоткрыть вкладку. `-shared` — с телефона и с компьютера
                # одновременно. `-noxdamage` — иначе картинка рассыпается.
                "-forever", "-shared", "-noxdamage", "-quiet",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(1.0)
        if self._процесс.poll() is not None:
            raise ManualLoginError("VNC не запустился")
        return self

    def __exit__(self, *_) -> None:
        _погасить(self._процесс)
        if self._файл_пароля:
            try:
                os.unlink(self._файл_пароля)
            except OSError:
                pass


def _погасить(процесс: subprocess.Popen | None) -> None:
    if процесс is None or процесс.poll() is not None:
        return
    процесс.terminate()
    try:
        процесс.wait(timeout=5)
    except subprocess.TimeoutExpired:
        процесс.kill()


# ── Сам сеанс ───────────────────────────────────────────────────────────────


# Публикатор под площадку аккаунта. Без этого ручной вход всегда открывал
# Instagram: у базового класса площадка инстаграмная по умолчанию, и владелец
# TikTok-аккаунта видел чужой сайт (замечено 14.09.2026).
ПУБЛИКАТОРЫ = {
    Platform.instagram: SocialMediaPublisher,
    Platform.tiktok: TikTokPublisher,
}


def _сеанс_sync(
    creds: PublisherAccount, пароль_vnc: str, срок_сек: float,
    platform: Platform = Platform.instagram,
    прервать=None,
) -> dict | None:
    """Поднять экран, VNC и браузер; дождаться входа. Возвращает сессию.

    Всё синхронно и в отдельном потоке: Playwright здесь синхронный, как и в
    публикаторе.
    """
    до = time.monotonic() + срок_сек
    with Экран(), ВНС(ЭКРАН, ПОРТ_VNC, пароль_vnc):
        публикатор = ПУБЛИКАТОРЫ.get(platform, SocialMediaPublisher)
        with публикатор(creds, видимый_экран=ЭКРАН) as publisher:
            publisher.открыть_вход()
            # Логин и пароль подставляем сами: набирать их руками в окне VNC
            # мучительно. Делается это здесь, на сервере, — пароль не уходит
            # в браузер человека и не появляется у него на экране открытым.
            # Кнопку «Войти» всё равно жмёт он: ради подтверждения, которое
            # мы пройти не можем, ручной вход и затевался.
            publisher.подставить_учётные_данные()
            if not publisher.дождаться_ручного_входа(до, прервать=прервать):
                return None
            return publisher.session_state()


async def провести(login_id: int) -> None:
    """Провести один сеанс ручного входа от начала до конца."""
    async with SessionMaker() as session:
        заявка = await session.get(ManualLogin, login_id)
        if заявка is None or заявка.status is not ManualLoginStatus.requested:
            return
        account = await session.get(Account, заявка.account_id)
        if account is None:
            заявка.status = ManualLoginStatus.failed
            заявка.message = "Аккаунт удалён"
            заявка.finished_at = datetime.now(UTC)
            await session.commit()
            return

        пароль = secrets.token_urlsafe(9)[:12]
        заявка.status = ManualLoginStatus.ready
        заявка.vnc_port = ПОРТ_VNC
        заявка.vnc_password = пароль
        # Срок отсчитываем от момента, когда браузер действительно поднялся:
        # заявка могла полежать в очереди, и отдавать человеку огрызок времени
        # нечестно.
        заявка.expires_at = datetime.now(UTC) + timedelta(minutes=СРОК_МИН)
        creds = PublisherAccount(
            id=str(account.id),
            login=account.login,
            password=decrypt(account.password_encrypted),
            totp_secret=decrypt(account.totp_secret_encrypted or "") or None,
            proxy=account.proxy,
            timezone=account.timezone,
            session_data=account.session_data,
        )
        логин, user_id, account_id = account.login, account.user_id, account.id
        площадка = account.platform
        await session.commit()

    try:
        # Проверка «сеанс ещё нужен» ходит из рабочего потока в этот цикл:
        # отмена приходит в другой процесс и видна только через базу.
        цикл = asyncio.get_running_loop()

        def прервать() -> bool:
            будущее = asyncio.run_coroutine_threadsafe(_отменена(login_id), цикл)
            try:
                return будущее.result(timeout=10)
            except Exception:  # noqa: BLE001 — сомнение не повод рвать сеанс
                return False

        состояние = await asyncio.to_thread(
            _сеанс_sync, creds, пароль, СРОК_МИН * 60, площадка, прервать
        )
    except ОтмененоПользователем:
        # Строку уже закрыл тот, кто отменял, — переписывать её незачем.
        logger.bind(module=MODULE).info(f"Ручной вход {логин}: закрыт человеком")
        return
    except Exception as e:  # noqa: BLE001 — фоновая задача не должна падать наружу
        await _закрыть(login_id, ManualLoginStatus.failed, str(e), логин, user_id, account_id)
        return

    if not состояние:
        await _закрыть(
            login_id, ManualLoginStatus.expired,
            "Вход не завершён за отведённое время", логин, user_id, account_id,
        )
        return

    async with SessionMaker() as session:
        заявка = await session.get(ManualLogin, login_id)
        account = await session.get(Account, account_id)
        if заявка is not None:
            заявка.status = ManualLoginStatus.done
            заявка.message = "Сессия получена"
            заявка.vnc_password = None  # пароль больше не нужен
            заявка.finished_at = datetime.now(UTC)
        if account is not None:
            account.session_data = состояние
            account.last_check = datetime.now(UTC)
            # Пауза снималась вручную, а теперь причина устранена: сессия
            # живая. Возвращаем аккаунт в работу сами — иначе человек вошёл,
            # а публикации всё равно стоят.
            if account.status is AccountStatus.paused:
                account.status = AccountStatus.active
        await notify(
            session, user_id, NotificationKind.success,
            "Вход выполнен",
            f"{логин}: сессия сохранена, аккаунт снова в работе",
            account_id=account_id,
        )
        await db_log(
            session, "INFO", MODULE,
            f"Ручной вход {логин}: сессия получена", account_id=account_id,
        )
        await session.commit()


async def _отменена(login_id: int) -> bool:
    """Заявку закрыли, пока браузер работал? Тогда сеанс пора сворачивать."""
    async with SessionMaker() as session:
        заявка = await session.get(ManualLogin, login_id)
        return заявка is None or заявка.status not in ЖИВЫЕ


async def _закрыть(
    login_id: int, статус: ManualLoginStatus, причина: str, логин, user_id, account_id
) -> None:
    async with SessionMaker() as session:
        заявка = await session.get(ManualLogin, login_id)
        if заявка is not None:
            заявка.status = статус
            заявка.message = причина
            заявка.vnc_password = None
            заявка.finished_at = datetime.now(UTC)
        await notify(
            session, user_id, NotificationKind.warning,
            "Ручной вход не завершён", f"{логин}: {причина}", account_id=account_id,
        )
        await db_log(
            session, "WARNING", MODULE,
            f"Ручной вход {логин}: {причина}", account_id=account_id,
        )
        await session.commit()


# ── Джоба воркера ───────────────────────────────────────────────────────────


async def scan_requests() -> int:
    """Подобрать заявки и провести сеанс. Один за круг: браузер один.

    Просроченные закрываем здесь же: человек мог закрыть вкладку, и заявка
    осталась бы висеть, занимая место следующей.
    """
    сейчас = datetime.now(UTC)
    async with SessionMaker() as session:
        протухшие = list(
            await session.scalars(
                select(ManualLogin).where(
                    ManualLogin.status.in_(ЖИВЫЕ), ManualLogin.expires_at < сейчас
                )
            )
        )
        for заявка in протухшие:
            заявка.status = ManualLoginStatus.expired
            заявка.message = заявка.message or "Срок ожидания вышел"
            заявка.vnc_password = None
            заявка.finished_at = сейчас
        if протухшие:
            await session.commit()

        следующая = await session.scalar(
            select(ManualLogin)
            .where(ManualLogin.status == ManualLoginStatus.requested)
            .order_by(ManualLogin.id)
            .limit(1)
        )
        login_id = следующая.id if следующая else None

    if login_id is None:
        return 0
    try:
        await провести(login_id)
    except Exception as e:  # noqa: BLE001 — джоба планировщика не должна падать
        logger.bind(module=MODULE).error(f"Сеанс ручного входа сорвался: {e}")
        return 0
    return 1
