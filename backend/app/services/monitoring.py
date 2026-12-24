"""Мониторинг аккаунтов (ТЗ 4.1-4.3).

Раз в шесть часов каждый рабочий аккаунт проверяется входом: жива ли
авторизация, доступен ли профиль, сколько подписчиков. Плюс пассивный сигнал
теневого бана — охват свежих публикаций против собственного среднего.

Активный детект теневого бана (публикация тестового ролика и поиск по хештегу)
ТЗ из MVP убрало: он жжёт контрольные аккаунты и ненадёжен. Здесь его нет.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select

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
    PublishVia,
    Post,
    PostStatus,
)
from app.services import proxy_check, rotation, tiktok_publisher
from app.services.notifications import notify
from app.services.publisher import (
    Account as PublisherAccount,
    ErrorKind,
    PublishError,
    check_account,
    годная_сессия,
)
from app.services.tasks import enqueue, task

MODULE = "health_check"

# Проверяющий на каждую площадку — как `ПУБЛИКАТОРЫ` в `posting.py`.
#
# До 15.09.2026 проверяющий был один, инстаграмный, и звался для аккаунта
# любой площадки. TikTok-аккаунт при этом уходил со своими куками на
# instagram.com, там его, разумеется, не узнавали, и каждые шесть часов
# рабочий аккаунт отправлялся на паузу с приговором «сессия отвергнута
# площадкой». `5x4esxblgdtioputs` в этот день опубликовал ролик в 10:00 и был
# объявлен мёртвым в 12:36 — при живой сессии и работающем прокси.
#
# Та же ошибка уже случалась в сборе метрик (`stats.py`), и лечится она тем же
# способом: разбор по площадке, а не один захардкоженный публикатор.
ПРОВЕРЯЮЩИЕ = {
    Platform.instagram: check_account,
    Platform.tiktok: tiktok_publisher.check_account,
}

# Проверяем рабочие аккаунты и те, что под подозрением: первым нужно
# подтверждение, вторым — шанс вернуться в строй (событие «восстановление»
# из ТЗ 4.3). Аккаунты на паузе не трогаем: их поставил на паузу чекпоинт или
# капча, и автоматический повторный вход только усугубит положение.
CHECKED_STATUSES = (AccountStatus.active, AccountStatus.shadow_banned)


def credentials(account: Account) -> PublisherAccount:
    return PublisherAccount(
        id=str(account.id),
        login=account.login,
        password=decrypt(account.password_encrypted),
        totp_secret=decrypt(account.totp_secret_encrypted or "") or None,
        proxy=account.proxy,
        timezone=account.timezone,
        session_data=account.session_data,
    )


async def check_all_accounts() -> None:
    """Джоба раз в шесть часов: поставить проверку каждому аккаунту."""
    async with SessionMaker() as session:
        accounts = list(
            await session.scalars(
                select(Account.id).where(
                    Account.status.in_(CHECKED_STATUSES),
                    Account.publish_via != PublishVia.vmos,
                )
            )
        )

    if not accounts:
        return
    if not settings.monitoring_enabled:
        async with SessionMaker() as session:
            await db_log(
                session, "INFO", MODULE,
                f"Проверка аккаунтов выключена (MONITORING_ENABLED=false), "
                f"в очереди было {len(accounts)}",
            )
            await session.commit()
        return

    for account_id in accounts:
        await enqueue("health_check", account_id=str(account_id))


@task("health_check", retry_delays=(600,))
async def check_account_task(account_id: str) -> None:
    """Проверка одного аккаунта (ТЗ 4.1 п.1)."""
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        if account is None:
            return
        if account.publish_via is PublishVia.vmos:
            return  # Browser cookies cannot verify a login held only on a phone.
        creds = credentials(account)
        user_id = account.user_id
        previous_status = account.status
        login = account.login
        platform = account.platform

    проверяющий = ПРОВЕРЯЮЩИЕ.get(platform)
    if проверяющий is None:
        # Новая площадка без своего проверяющего. Молча пропускаем и говорим
        # об этом в журнал: чужой проверяющий дал бы не «не знаю», а ложный
        # отказ — и увёл бы рабочий аккаунт на паузу.
        async with SessionMaker() as session:
            await db_log(
                session, "WARNING", MODULE,
                f"Аккаунт {login}: проверки для площадки "
                f"{getattr(platform, 'value', platform)} нет — пропускаем",
                account_id=UUID(account_id),
            )
            await session.commit()
        return

    # Пояс выясняем до проверки: браузер в ней уже поднимается, и знать пояс
    # лучше заранее.
    if creds.proxy and not creds.timezone:
        async with SessionMaker() as session:
            account = await session.get(Account, UUID(account_id))
            if account is not None:
                creds.timezone = await proxy_check.выяснить_пояс(session, account)

    try:
        profile, session_state = await проверяющий(creds)
    except Exception as raw:  # noqa: BLE001 — статус аккаунта важнее типа ошибки
        # Ловим всё, а не только `PublishError`: Playwright бросает свои
        # исключения (`net::ERR_...`), и раньше они улетали мимо обработчика —
        # аккаунт оставался без отметки о проверке, а причина терялась.
        error = (
            raw if isinstance(raw, PublishError) else PublishError(ErrorKind.unknown, str(raw))
        )
        await _handle_failure(account_id, user_id, login, error)
        return

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        if account is None:
            return

        account.last_check = datetime.now(UTC)
        # Только годный снимок: снимок без ключевой куки затёр бы живую
        # сессию обломками, и аккаунт умер бы до ручного входа.
        if годная_сессия(session_state):
            account.session_data = session_state
        if profile.get("followers") is not None:
            account.followers = int(profile["followers"])

        if not profile.get("available"):
            # Вход прошёл, а профиль не отдаётся — это подозрительно, но не бан:
            # страница могла не открыться из-за прокси. Пишем в лог и ждём
            # следующей проверки.
            await db_log(
                session, "WARNING", MODULE,
                f"Аккаунт {login}: вход прошёл, но профиль недоступен",
                account_id=account.id,
            )
            await session.commit()
            return

        await применить_приговор(session, account, user_id)

        await db_log(
            session, "INFO", MODULE,
            f"Аккаунт {login} проверен: статус {account.status.value}, "
            f"подписчиков {account.followers}",
            account_id=account.id,
        )
        await session.commit()


async def _уже_сообщали(session, account_id, message: str, часов: int = 24) -> bool:
    """Жаловались ли на то же самое за последние сутки.

    Проверка приходит раз в шесть часов, и аккаунт с мёртвой сессией теперь
    остаётся в работе — то есть та же жалоба приходила бы четыре раза в день.
    Отдельного поля под это заводить незачем: журнал уже хранит и текст, и
    время.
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


async def _handle_failure(account_id: str, user_id, login: str, error: PublishError) -> None:
    """Вход не удался.

    ТЗ 4.1 говорит «не удалась авторизация → banned», но неверный пароль и
    капча — не бан, а повод снять аккаунт с линии до вмешательства владельца.
    Баним только когда площадка прямо сказала, что аккаунт отключён.
    """
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        if account is None:
            return

        account.last_check = datetime.now(UTC)
        if error.kind is ErrorKind.banned:
            account.status = AccountStatus.banned
            replacement, moved = await rotation.rotate(session, account)
            await notify(
                session, user_id, NotificationKind.error,
                "Аккаунт заблокирован",
                f"{login}: {error.message}."
                + (
                    f" Очередь ({moved}) ушла на {replacement.login}."
                    if replacement is not None
                    else f" Заменить некем — снято с расписания: {moved}."
                ),
                account_id=account.id,
            )
        elif error.kind is ErrorKind.challenge:
            # Чекпоинт держит площадка: пока человек его не пройдёт, лезть
            # туда нельзя ничем — ни публикацией, ни прогревом.
            account.status = AccountStatus.paused
            await notify(
                session, user_id, NotificationKind.error,
                "Аккаунт на паузе",
                f"{login}: {error.message}",
                account_id=account.id,
            )
        elif error.kind is ErrorKind.auth:
            # Мёртвая сессия — это НЕ повод снимать аккаунт с линии.
            #
            # Проверка ходит только по сохранённой сессии (`resume_session`),
            # пароля она не вводит намеренно. Значит её «сессии нет» отвечает
            # на вопрос «жива ли сессия», а не «работает ли аккаунт»: у
            # публикации свой вход, и она вполне может зайти паролем. Так и
            # вышло 15.09.2026 — `narezushki` сняли с линии в 00:37, а в 10:20
            # публикатор спокойно вошёл и дошёл до загрузки файла.
            #
            # Поэтому говорим человеку, что нужен ручной вход, и оставляем
            # аккаунт в работе. Если публиковать и правда нечем, это выяснится
            # на первой же публикации — там отказ настоящий, и пауза оттуда.
            if not await _уже_сообщали(session, account.id, error.message):
                await notify(
                    session, user_id, NotificationKind.warning,
                    "Нужен ручной вход",
                    f"{login}: {error.message}. Аккаунт оставлен в работе — "
                    f"публикация попробует войти сама.",
                    account_id=account.id,
                )
        else:
            # Таймаут или сетевая ошибка — не повод менять статус, повторим
            # через десять минут (см. retry_delays задачи).
            await db_log(
                session, "WARNING", MODULE,
                f"Аккаунт {login}: проверка не удалась ({error.message})",
                account_id=account.id,
            )
            await session.commit()
            raise RuntimeError(error.message)

        await db_log(
            session, "ERROR", MODULE,
            f"Аккаунт {login}: {error.kind.value} — {error.message}",
            account_id=account.id,
        )
        await session.commit()


# Сколько последних публикаций смотрим на признаки «не работал никогда».
# С запасом: правилам нужно по три, но между ними попадаются и отменённые, и
# те, что ещё в расписании.
ЗАПАС_СУДЕБ = 20

# Почему судьба публикации — это про аккаунт, а не про публикацию.
#
# Правило про просадку (`reach_verdict`) ловит только «был хороший, стал
# плохой»: ему нужно шесть публикаций со статистикой и база охвата выше сотни
# просмотров. Купленный аккаунт, которого площадка режет с первого дня, такой
# истории не наберёт никогда — базы для сравнения нет, и приговор выходил
# «судить не о чем». Аккаунт оставался активным и продолжал получать очередь.
#
# Так и вышло с `Juliana.Kate3`: семь роликов в студии, у всех ноль просмотров,
# публичных ссылок нет — а по нашим меркам аккаунт был здоров. Причём его ролики
# в выборку правила не попадали вовсе: оно смотрит только на `published` со
# статистикой, а невыпущенные уходят в `pending_review` и дальше в `failed`.
ПРОСАДКА = "охват свежих публикаций резко ниже обычного"
НЕ_ВЫПУСКАЮТ = "площадка приняла последние публикации ({сколько}), но не выпустила ни одной"


@dataclass(frozen=True)
class Судьба:
    """Что стало с одной публикацией — в объёме, нужном для приговора."""

    #: Площадка приняла файл. Отличает теневой бан от сбоя у нас: при сбое
    #: загрузки `actual_time` не ставится вовсе, и такие публикации в признак не
    #: попадают. Иначе упавший прокси разом объявил бы забаненными всех.
    принят: bool
    #: У ролика есть публичная страница.
    вышел: bool
    #: Просмотры. `None` — статистики нет, судить по ней нельзя.
    просмотры: int | None
    #: Сколько часов прошло с отправки. `None` — неизвестно.
    возраст_ч: float | None


def _судьба(post: Post, сейчас: datetime) -> Судьба:
    отправлено = post.actual_time
    if отправлено is not None and отправлено.tzinfo is None:
        отправлено = отправлено.replace(tzinfo=UTC)
    статистика = post.stats_json or {}
    return Судьба(
        принят=отправлено is not None,
        вышел=post.status is PostStatus.published and bool(post.post_url),
        просмотры=(
            int(статистика.get("views", 0) or 0)
            if post.stats_json is not None and post.status is PostStatus.published
            else None
        ),
        возраст_ч=(
            (сейчас - отправлено).total_seconds() / 3600.0
            if отправлено is not None
            else None
        ),
    )


def приговор(судьбы: list[Судьба], охваты: list[int]) -> tuple[bool | None, str]:
    """Режет ли площадка аккаунт. `(True|False|None, причина)`.

    `судьбы` и `охваты` идут от свежих к старым. Причина нужна не для красоты:
    без неё уведомление говорит «охват просел» и на том аккаунте, где ролики
    вообще не выходят, — человек пойдёт искать просадку, которой нет.

    Низкие просмотры сами по себе не доказывают ограничение аккаунта: у нового
    профиля без аудитории их может почти не быть. Приговор по охвату возможен
    только при просадке относительно собственной истории аккаунта.
    """
    сколько_молчат = max(1, settings.shadow_ban_silent_posts)
    if len(судьбы) >= сколько_молчат:
        свежие = судьбы[:сколько_молчат]
        if all(с.принят and not с.вышел for с in свежие):
            return True, НЕ_ВЫПУСКАЮТ.format(сколько=сколько_молчат)

    просадка = reach_verdict(охваты)
    if просадка is not None:
        return просадка, ПРОСАДКА if просадка else ""

    # Истории для сравнения нет, но свежий ролик вышел и его смотрят — значит
    # аккаунт жив. Без этого он не смог бы выйти из теневого бана: правило про
    # просадку на короткой истории молчит навсегда.
    свежий = судьбы[0] if судьбы else None
    if (
        свежий is not None
        and свежий.вышел
        and свежий.просмотры is not None
        and свежий.просмотры > settings.shadow_ban_dead_views
    ):
        return False, ""
    return None, ""


# Статусы, которые приговор менять не вправе. `banned` — решение площадки,
# `paused` — след чекпоинта или капчи. Оба поставлены по причине, которой
# приговор не знает, и перебивать их он не должен.
ПРИГОВОР_НЕ_ТРОГАЕТ = (AccountStatus.banned, AccountStatus.paused)


async def применить_приговор(
    session, account: Account, user_id, *, лечить: bool = True
) -> bool | None:
    """Вынести аккаунту приговор по судьбе его публикаций и применить его.

    Отдельно от проверки аккаунта, потому что зовут из двух мест. Проверка ходит
    плановым обходом раз в шесть часов. А признак «площадка приняла ролик и не
    выпустила» появляется в другой момент — когда подтверждение сдаётся, — и
    ждать до обхода значит дать аккаунту полдня тратить очередь впустую.

    Браузер здесь не нужен вовсе: приговор складывается из двух запросов к базе.
    Поэтому это обычный вызов, а не поставленная задача: задача поднимала бы
    браузер ради того, что и так посчитано, и — как выяснилось на тестах —
    доживала бы до сноса таблиц.

    `лечить=False` — только разобраться с подозрением, не объявлять аккаунт
    здоровым. Так зовёт подтверждение публикаций: оно знает ровно один признак и
    не проверяло ни сессию, ни профиль, так что говорить по нему «всё хорошо» не
    вправе. Проверка аккаунта — вправе: она только что зашла браузером и
    прочитала профиль, и для нового аккаунта это и есть выход на линию.
    """
    было = account.status
    if было in ПРИГОВОР_НЕ_ТРОГАЕТ:
        return None
    подозрение, причина = await evaluate_reach(session, account)

    if подозрение is False and было is AccountStatus.shadow_banned:
        account.status = AccountStatus.active
        await notify(
            session, user_id, NotificationKind.success,
            "Аккаунт восстановился",
            # Раньше здесь говорилось про охват. Но вернуться аккаунт может и
            # оттуда, где ролики не выходили вовсе, — тогда про охват неправда.
            f"{account.login}: ролики снова выходят и их смотрят.",
            account_id=account.id,
            telegram=True,
        )
    elif подозрение is True and было is not AccountStatus.shadow_banned:
        account.status = AccountStatus.shadow_banned
        replacement, moved = await rotation.rotate(session, account)
        await notify(
            session, user_id, NotificationKind.warning,
            "Подозрение на теневой бан",
            f"{account.login}: {причина}."
            + (
                f" Очередь ({moved}) ушла на {replacement.login}."
                if replacement is not None
                else f" Заменить некем — снято с расписания: {moved}."
            ),
            account_id=account.id,
        )
    elif было is AccountStatus.shadow_banned:
        # Подозрение осталось в силе — статус не трогаем.
        pass
    elif лечить:
        account.status = AccountStatus.active
    return подозрение


async def evaluate_reach(session, account: Account) -> tuple[bool | None, str]:
    """Пассивный сигнал теневого бана (ТЗ 4.1 п.2).

    Два запроса, а не один, и это нарочно. Правилу про просадку нужны только
    вышедшие публикации со статистикой — таким оно и было. Правилам про
    «не выходят» нужны последние публикации в любом состоянии, включая отказы:
    в них-то признак и лежит.
    """
    охваты = [
        int((p.stats_json or {}).get("views", 0) or 0)
        for p in await session.scalars(
            select(Post)
            .where(
                Post.account_id == account.id,
                Post.status == PostStatus.published,
                Post.stats_json.is_not(None),
            )
            .order_by(Post.actual_time.desc().nullslast())
        )
    ]

    сейчас = datetime.now(UTC)
    последние = list(
        await session.scalars(
            select(Post)
            .where(
                Post.account_id == account.id,
                Post.status.in_((PostStatus.published, PostStatus.failed)),
            )
            .order_by(Post.actual_time.desc().nullslast(), Post.scheduled_time.desc())
            .limit(ЗАПАС_СУДЕБ)
        )
    )
    return приговор([_судьба(p, сейчас) for p in последние], охваты)


def reach_verdict(views: list[int]) -> bool | None:
    """Чистая функция решения — её и проверяют тесты.

    `views` идут от свежих к старым.
    """
    recent_count = settings.shadow_ban_recent_posts
    if len(views) < recent_count + settings.shadow_ban_min_history:
        return None

    recent = views[:recent_count]
    history = views[recent_count:]
    baseline = sum(history) / len(history)
    if baseline < settings.shadow_ban_min_views:
        # На околонулевом охвате отношение ничего не значит.
        return None

    current = sum(recent) / len(recent)
    if current < baseline * settings.shadow_ban_drop_ratio:
        return True
    if current >= baseline * settings.shadow_ban_recovery_ratio:
        return False
    # Промежуточная зона: не просело и не восстановилось.
    return None
