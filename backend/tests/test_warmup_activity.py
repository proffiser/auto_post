"""Живой прогрев: лимиты, расписание, запрет публиковать до разминки.

Браузер здесь не поднимается — он проверяется вживую. Проверяется то, что
вокруг: сколько лайков разрешено, когда пора заходить, пускать ли аккаунт
публиковать и что происходит, когда площадка показала ограничение.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import Account, AccountStatus, Post, PostStatus, WarmupAction, WarmupKind
from app.services import warmup_activity
from tests.test_posts import make_account


async def _аккаунт(client, login="warm_bot") -> UUID:
    return UUID(await make_account(client, login))


async def _состарить(account_id: UUID, дней: int) -> None:
    """Сдвинуть дату создания назад — так проверяется нарастание по дням."""
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        account.created_at = datetime.now(UTC) - timedelta(days=дней)
        await session.commit()


async def _добавить(account_id: UUID, kind: WarmupKind, часов_назад: float = 0.0) -> None:
    async with SessionMaker() as session:
        session.add(
            WarmupAction(
                account_id=account_id,
                kind=kind,
                created_at=datetime.now(UTC) - timedelta(hours=часов_назад),
            )
        )
        await session.commit()


# ── Лимит лайков ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("день", "ожидаем"),
    [(0, 0), (1, 2), (2, 3)],
)
async def test_likes_ramp_up_by_warmup_day(auth_client, день, ожидаем):
    """Лайки нарастают по дням, а в первый день их нет вовсе.

    Свежий аккаунт, который сразу начинает лайкать, ведёт себя нетипично —
    поэтому первая ступень нулевая.
    """
    account_id = await _аккаунт(auth_client, f"ramp{день}")
    await _состарить(account_id, день)

    async with SessionMaker() as session:
        account = await session.get(Account, account_id)

    assert warmup_activity.лимит_лайков(account) == ожидаем


async def test_active_account_uses_the_after_warmup_limit(auth_client):
    """После прогрева темп фиксируется, а не растёт дальше."""
    account_id = await _аккаунт(auth_client, "grown")
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        account.status = AccountStatus.active
        await session.commit()
        account = await session.get(Account, account_id)

    assert warmup_activity.лимит_лайков(account) == settings.warmup_likes_after


# ── Пробный лимит подписок ────────────────────────────────────────────────


async def test_follow_trial_stops_at_total_cap(auth_client, monkeypatch):
    account_id = await _аккаунт(auth_client, "follow_cap")
    monkeypatch.setattr(settings, "warmup_follows_total", 2)
    await _добавить(account_id, WarmupKind.follow, часов_назад=48)
    await _добавить(account_id, WarmupKind.follow, часов_назад=24)

    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        quota, _, chance = await warmup_activity.план_подписки(session, account)

    assert (quota, chance) == (0, 0.0)


async def test_follow_trial_respects_rolling_day_and_tapers(auth_client, monkeypatch):
    account_id = await _аккаунт(auth_client, "follow_daily")
    monkeypatch.setattr(settings, "warmup_follows_total", 100)
    monkeypatch.setattr(settings, "warmup_follows_early_daily", 2)
    monkeypatch.setattr(settings, "warmup_follows_late_daily", 1)

    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        assert (await warmup_activity.план_подписки(session, account))[0] == 1

    await _добавить(account_id, WarmupKind.follow, часов_назад=1)
    await _добавить(account_id, WarmupKind.follow, часов_назад=2)
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        assert (await warmup_activity.план_подписки(session, account))[0] == 0

    # На восьмой день достаточно уже одной подписки за последние сутки.
    await _добавить(account_id, WarmupKind.follow, часов_назад=8 * 24)
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        assert (await warmup_activity.план_подписки(session, account))[0] == 0


async def test_follow_click_is_counted_if_later_browser_step_fails(auth_client, monkeypatch):
    """Принятый клик нельзя повторять после ошибки браузера."""
    from sqlalchemy import select

    from app.services.publisher import ErrorKind, PublishError

    account_id = await _аккаунт(auth_client, "follow_interrupted")

    def interrupted(*args, **kwargs):
        raise warmup_activity.ПрерванныйПрогрев(
            PublishError(ErrorKind.timeout, "браузер остановился"),
            [(WarmupKind.follow, "https://www.instagram.com/author/", 0.0, "clicked")],
        )

    monkeypatch.setattr(warmup_activity, "_провести_sync", interrupted)
    await warmup_activity.провести_сеанс(account_id)

    async with SessionMaker() as session:
        targets = list(
            await session.scalars(
                select(WarmupAction.target).where(
                    WarmupAction.account_id == account_id,
                    WarmupAction.kind == WarmupKind.follow,
                )
            )
        )
    assert targets == ["https://www.instagram.com/author/"]


# ── Когда заходить ──────────────────────────────────────────────────────────


async def test_quiet_hours_block_the_session(auth_client, monkeypatch):
    """Ночью по поясу аккаунта заходов нет."""
    account_id = await _аккаунт(auth_client, "sleeper")
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)

    # Пояс аккаунта выводится из его идентификатора, поэтому проверяем через
    # подмену: важно поведение вокруг границ, а не конкретный часовой пояс.
    monkeypatch.setattr(settings, "warmup_quiet_from", 1)
    monkeypatch.setattr(settings, "warmup_quiet_to", 8)
    monkeypatch.setattr(warmup_activity.device_emulation, "timezone_for", lambda _: "UTC")

    ночь = datetime(2026, 9, 10, 3, 0, tzinfo=UTC)
    день = datetime(2026, 9, 10, 15, 0, tzinfo=UTC)
    assert warmup_activity.тихий_час(account, ночь) is True
    assert warmup_activity.тихий_час(account, день) is False


async def test_daily_session_cap_is_respected(auth_client, monkeypatch):
    """Больше разрешённого числа заходов в сутки не делаем."""
    account_id = await _аккаунт(auth_client, "busy")
    monkeypatch.setattr(settings, "instagram_warmup_sessions_min", 2)
    monkeypatch.setattr(settings, "instagram_warmup_sessions_max", 2)
    monkeypatch.setattr(warmup_activity.device_emulation, "timezone_for", lambda _: "UTC")
    monkeypatch.setattr(warmup_activity.random, "random", lambda: 0.0)  # жребий всегда «да»
    monkeypatch.setattr(settings, "warmup_quiet_from", 0)
    monkeypatch.setattr(settings, "warmup_quiet_to", 0)

    await _добавить(account_id, WarmupKind.session, часов_назад=6)
    await _добавить(account_id, WarmupKind.session, часов_назад=3)

    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        assert await warmup_activity.пора_греть(session, account) is False


async def test_tiktok_uses_its_own_daily_target(auth_client, monkeypatch):
    """TikTok получает четыре или пять заходов, несмотря на общий предел три."""
    from app.db.models import Platform

    account_id = await _аккаунт(auth_client, "tt_daily_target")
    await _площадка(account_id, Platform.tiktok)
    monkeypatch.setattr(settings, "tiktok_warmup_sessions_min", 4)
    monkeypatch.setattr(settings, "tiktok_warmup_sessions_max", 4)
    monkeypatch.setattr(settings, "warmup_sessions_per_day", 3)
    monkeypatch.setattr(settings, "warmup_quiet_from", 0)
    monkeypatch.setattr(settings, "warmup_quiet_to", 0)
    monkeypatch.setattr(warmup_activity.random, "random", lambda: 0.0)

    for часов in (12, 9, 6):
        await _добавить(account_id, WarmupKind.session, часов_назад=часов)
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        assert warmup_activity.цель_сеансов(account) == 4
        assert await warmup_activity.пора_греть(session, account) is True

    await _добавить(account_id, WarmupKind.session, часов_назад=3)
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        assert await warmup_activity.пора_греть(session, account) is False


async def test_instagram_uses_four_to_five_daily_visits(auth_client, monkeypatch):
    """У Instagram свой предел 4–5, несмотря на прежний общий предел три."""
    account_id = await _аккаунт(auth_client, "ig_daily_target")
    monkeypatch.setattr(settings, "instagram_warmup_sessions_min", 4)
    monkeypatch.setattr(settings, "instagram_warmup_sessions_max", 4)
    monkeypatch.setattr(settings, "warmup_sessions_per_day", 3)
    monkeypatch.setattr(settings, "warmup_quiet_from", 0)
    monkeypatch.setattr(settings, "warmup_quiet_to", 0)
    monkeypatch.setattr(warmup_activity.random, "random", lambda: 0.0)
    for часов in (12, 9, 6):
        await _добавить(account_id, WarmupKind.session, часов_назад=часов)

    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        assert warmup_activity.цель_сеансов(account) == 4
        assert await warmup_activity.пора_греть(session, account) is True

    await _добавить(account_id, WarmupKind.session, часов_назад=3)
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        assert await warmup_activity.пора_греть(session, account) is False


async def test_gap_between_sessions_is_respected(auth_client, monkeypatch):
    """Сразу после захода второй не делаем — человек так не ходит."""
    account_id = await _аккаунт(auth_client, "hasty")
    monkeypatch.setattr(settings, "warmup_gap_hours", 2.5)
    monkeypatch.setattr(settings, "instagram_warmup_sessions_min", 5)
    monkeypatch.setattr(settings, "instagram_warmup_sessions_max", 5)
    monkeypatch.setattr(settings, "warmup_quiet_from", 0)
    monkeypatch.setattr(settings, "warmup_quiet_to", 0)
    monkeypatch.setattr(warmup_activity.device_emulation, "timezone_for", lambda _: "UTC")
    monkeypatch.setattr(warmup_activity.random, "random", lambda: 0.0)

    await _добавить(account_id, WarmupKind.session, часов_назад=0.5)

    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        assert await warmup_activity.пора_греть(session, account) is False


async def test_paused_account_is_not_warmed(auth_client, monkeypatch):
    """Аккаунт на паузе не трогаем: пауза и означает «ждём человека»."""
    account_id = await _аккаунт(auth_client, "paused_one")
    monkeypatch.setattr(warmup_activity.device_emulation, "timezone_for", lambda _: "UTC")
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        account.status = AccountStatus.paused
        await session.commit()
        account = await session.get(Account, account_id)
        assert await warmup_activity.пора_греть(session, account) is False


# ── Публикация не ждёт прогрева ─────────────────────────────────────────────


async def test_fresh_instagram_account_can_post_before_warmup(auth_client, monkeypatch):
    """Длинные заходы Instagram не откладывают наступивший пост."""
    monkeypatch.setattr(settings, "warmup_sessions_before_post", 2)
    account_id = await _аккаунт(auth_client, "green")
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        assert await warmup_activity.готов_публиковать(session, account) is True


async def test_instagram_on_vmos_does_not_wait_for_tiktok_phone_warmup(auth_client, monkeypatch):
    """VMOS Instagram has no warmup runner; publication must not wait for it."""
    from app.db.models import Platform, PublishVia

    monkeypatch.setattr(settings, "warmup_sessions_before_post", 2)
    account_id = await _аккаунт(auth_client, "ig_phone_no_warmup")
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        account.platform = Platform.instagram
        account.publish_via = PublishVia.vmos
        account.vmos_pad_code = "TEST-IG-PHONE"
        await session.commit()
        assert await warmup_activity.сеансов_было(session, account_id) == 0
        assert await warmup_activity.готов_публиковать(session, account) is True


async def test_account_is_allowed_after_enough_sessions(auth_client, monkeypatch):
    """Сделал нужное число заходов — можно."""
    monkeypatch.setattr(settings, "warmup_sessions_before_post", 2)
    account_id = await _аккаунт(auth_client, "warmed")
    await _добавить(account_id, WarmupKind.session, часов_назад=5)
    await _добавить(account_id, WarmupKind.session, часов_назад=2)

    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        assert await warmup_activity.готов_публиковать(session, account) is True


async def test_threshold_of_zero_disables_the_gate(auth_client, monkeypatch):
    """Порог 0 — ждать не надо вовсе."""
    monkeypatch.setattr(settings, "warmup_sessions_before_post", 0)
    account_id = await _аккаунт(auth_client, "nogate")
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        assert await warmup_activity.готов_публиковать(session, account) is True


async def test_instagram_publication_is_not_postponed_by_warmup(auth_client, monkeypatch):
    """Реальная задача публикации проходит без завершённых заходов Instagram."""
    from app.services import posting
    from tests.test_posting import prepare, publisher_returning, schedule  # noqa: F401

    monkeypatch.setattr(settings, "warmup_sessions_before_post", 2)
    publisher = publisher_returning()
    _, account_id, post_id = await prepare(auth_client, monkeypatch, publisher)

    await posting.publish_post(int(post_id))

    async with SessionMaker() as session:
        post = await session.get(Post, int(post_id))

    assert len(publisher.calls) == 1
    assert post.status is PostStatus.published


# ── Прогрев не снимает аккаунт с линии ──────────────────────────────────────


async def _сорвать(monkeypatch, kind, message: str) -> None:
    """Заставить заход прогрева упасть с нужным видом ошибки."""
    from app.services.publisher import ErrorKind, PublishError  # noqa: F401

    def падать(*args, **kwargs):
        raise PublishError(kind, message)

    monkeypatch.setattr(warmup_activity, "_провести_sync", падать)


async def _уведомления() -> list:
    from sqlalchemy import select

    from app.db.models import Notification

    async with SessionMaker() as session:
        return list(await session.scalars(select(Notification)))


async def test_dead_session_does_not_pause_the_account(auth_client, monkeypatch):
    """Прогреву не зайти — публикации, может быть, и зайдёт.

    Прогрев ходит ТОЛЬКО по сохранённой сессии: пароля у него нет намеренно.
    Значит его «сессии нет» отвечает про прогрев, а не про аккаунт — у
    публикации свой вход. 15.09.2026 прогрев снял `narezushki` с линии в
    10:11, а в 10:20 публикатор вошёл и дошёл до загрузки файла.
    """
    from app.services.publisher import ErrorKind

    account_id = await _аккаунт(auth_client, "warm_no_session")
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        account.status = AccountStatus.active
        await session.commit()
    await _сорвать(monkeypatch, ErrorKind.auth, "Сохранённой сессии нет")

    await warmup_activity.провести_сеанс(account_id)

    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
    assert account.status is AccountStatus.active, "прогрев снял аккаунт с линии зря"
    assert not any("остановлен" in i.title for i in await _уведомления())


async def test_challenge_still_pauses_the_account(auth_client, monkeypatch):
    """Чекпоинт — другое дело: туда нельзя ничем, пока не придёт человек."""
    from app.services.publisher import ErrorKind

    account_id = await _аккаунт(auth_client, "warm_challenge")
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        account.status = AccountStatus.active
        await session.commit()
    await _сорвать(monkeypatch, ErrorKind.challenge, "подтвердите, что это вы")

    await warmup_activity.провести_сеанс(account_id)

    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
    assert account.status is AccountStatus.paused
    assert any("остановлен" in i.title for i in await _уведомления())


async def test_the_same_complaint_is_not_repeated_every_seventeen_minutes(
    auth_client, monkeypatch
):
    """Прогрев просыпается каждые 17 минут — жаловаться столько же раз нельзя."""
    from app.services.publisher import ErrorKind

    account_id = await _аккаунт(auth_client, "warm_spam")
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        account.status = AccountStatus.active
        await session.commit()
    await _сорвать(monkeypatch, ErrorKind.auth, "Сохранённой сессии нет")

    await warmup_activity.провести_сеанс(account_id)
    await warmup_activity.провести_сеанс(account_id)
    await warmup_activity.провести_сеанс(account_id)

    сообщения = [i for i in await _уведомления() if "пропущен" in i.title]
    assert len(сообщения) == 1, f"уведомлений {len(сообщения)}, а заходов было три"


# ── Площадка без прогрева не держит публикации ──────────────────────────────


async def _площадка(account_id: UUID, platform) -> None:
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        account.platform = platform
        account.status = AccountStatus.warming_up
        await session.commit()


async def test_platform_without_a_warmup_does_not_hold_publications(auth_client, monkeypatch):
    """Площадку, которую мы не умеем греть, публикация не ждёт.

    21.09.2026: `пора_греть` для TikTok молча отвечала «не сейчас», а
    `готов_публиковать` требовала два захода. Заходов не случалось никогда, и
    `Juliana.Kate3` должен был трое суток числиться прогревающимся, ничего не
    делая, — а его публикации ездить вперёд на 40 минут по кругу, пока срок не
    выйдет сам. Прогрев для TikTok с тех пор написан, но само правило нужно:
    следующая площадка появится раньше, чем заход для неё.
    """
    from app.db.models import Platform

    monkeypatch.setattr(settings, "warmup_sessions_before_post", 2)
    # Убираем заход для площадки — ровно то состояние, в котором был TikTok.
    monkeypatch.delitem(warmup_activity.ПРОГРЕВЫ, Platform.tiktok)
    account_id = await _аккаунт(auth_client, "tt_warm")
    await _площадка(account_id, Platform.tiktok)

    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        assert await warmup_activity.готов_публиковать(session, account) is True
        assert await warmup_activity.сеансов_было(session, account_id) == 0, (
            "заходов и правда не было — держать публикацию было не за чем"
        )


async def test_tiktok_sessions_do_not_delay_publication(auth_client, monkeypatch):
    """Длинный заход TikTok идёт отдельно: пост не ждёт его завершения."""
    from app.db.models import Platform

    monkeypatch.setattr(settings, "warmup_sessions_before_post", 2)
    account_id = await _аккаунт(auth_client, "tt_real_warm")
    await _площадка(account_id, Platform.tiktok)

    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        assert await warmup_activity.готов_публиковать(session, account) is True


async def test_instagram_sessions_do_not_delay_publication(auth_client, monkeypatch):
    """Instagram публикует по расписанию без ожидания двух заходов."""
    from app.db.models import Platform

    monkeypatch.setattr(settings, "warmup_sessions_before_post", 2)
    account_id = await _аккаунт(auth_client, "ig_warm")
    await _площадка(account_id, Platform.instagram)

    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        assert await warmup_activity.готов_публиковать(session, account) is True


async def test_both_checks_share_one_list_of_platforms(auth_client):
    """Условие площадки — одно на оба места, иначе они снова разойдутся."""
    import inspect
    from app.db.models import Platform

    # Обход тоже: именно он оставался третьим местом, где площадка стояла
    # отдельно, и пережил сведение первых двух.
    for функция in (
        warmup_activity.пора_греть,
        warmup_activity.scan_accounts,
    ):
        исходник = inspect.getsource(функция)
        код = "\n".join(s for s in исходник.splitlines() if not s.lstrip().startswith("#"))
        решает_через_общее = any(
            имя in код for имя in ("греем_аккаунт(", "греем_площадку(", "ПРОГРЕВЫ")
        )
        assert решает_через_общее, f"{функция.__name__} решает про площадку сам по себе"
        assert "Platform.instagram" not in код, (
            f"{функция.__name__} зашил площадку вместо общего списка"
        )

    # Список один — сами заходы. Второго перечня площадок быть не должно.
    assert set(warmup_activity.ПРОГРЕВЫ) == set(Platform), "площадка осталась без прогрева"
    assert all(warmup_activity.греем_площадку(p) for p in warmup_activity.ПРОГРЕВЫ)
    assert len(set(warmup_activity.ПРОГРЕВЫ.values())) == len(warmup_activity.ПРОГРЕВЫ), (
        "две площадки делят один заход — ленты у них разные"
    )


# ── Длительный заход Instagram ─────────────────────────────────────────────


def _заход_instagram():
    class Страница:
        url = "https://www.instagram.com/explore/"

        def goto(self, адрес, **kwargs):
            self.url = адрес

        def evaluate(self, script):
            return 30.0 if script == warmup_activity.ДЛИТЕЛЬНОСТЬ_JS else None

    page = Страница()
    publisher = type("Публикатор", (), {
        "page": page,
        "log": __import__("loguru").logger,
        "account": type("Кто", (), {"login": "ig"})(),
        "base_url": "https://www.instagram.com",
        "_dismiss_dialogs": lambda self: None,
    })()
    visit = warmup_activity.Прогрев(publisher)
    visit._проверить = lambda where: None
    visit._листать = lambda seconds: warmup_activity.time.sleep(min(3.0, seconds))
    round_number = [0]

    def links(count):
        round_number[0] += 1
        return [f"/reel/{round_number[0]}-{n}/" for n in range(count)]

    visit._ссылки_роликов = links
    return visit


def test_instagram_warmup_spends_ten_minutes_in_feed(monkeypatch):
    """Просмотр продолжается до времени захода, а не до девятого ролика."""
    clock = [0.0]
    monkeypatch.setattr(settings, "instagram_warmup_minutes_min", 10)
    monkeypatch.setattr(settings, "instagram_warmup_minutes_max", 10)
    monkeypatch.setattr(warmup_activity.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(warmup_activity.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))

    summary = _заход_instagram().провести(лимит_лайков=0)

    assert 600 <= summary["длительность_захода"] <= 630
    assert summary["просмотрено"] > 9
    assert summary["вытеснен"] is False


def test_instagram_warmup_yields_to_posting(monkeypatch):
    """Появившаяся публикация прерывает заход в течение нескольких секунд."""
    from app.services import browser_priority

    clock = [0.0]
    requested = [False]

    def sleep(seconds):
        clock[0] += seconds
        if clock[0] >= 5 and not requested[0]:
            browser_priority.posting_started()
            requested[0] = True

    monkeypatch.setattr(warmup_activity.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(warmup_activity.time, "sleep", sleep)
    try:
        summary = _заход_instagram().провести(лимит_лайков=0)
    finally:
        if requested[0]:
            browser_priority.posting_finished()

    assert summary["вытеснен"] is True
    assert summary["длительность_захода"] < 15


# ── Заход TikTok ────────────────────────────────────────────────────────────


class ЛентаTikTok:
    """Макет вертикального пейджера: ролик играет, «дальше» листает."""

    def __init__(self, роликов: int = 5) -> None:
        self.номер = 0
        self.роликов = роликов
        self.переходы = 0
        self.лайки: list[int] = []
        self.url = "https://www.tiktok.com/foryou"

    # то, что зовёт заход
    def goto(self, адрес, **k):
        self.url = адрес

    def wait_for_timeout(self, мс):
        pass

    def evaluate(self, js):
        return 1.0  # ролик на секунду: досмотр коротким не мешает прогону

    def inner_text(self, *a, **k):
        return "лента"

    def locator(self, селектор):
        лента = self

        class Кнопка:
            @property
            def first(self):
                return self

            def is_visible(self, timeout=0):
                return ("next" in селектор and лента.номер < лента.роликов - 1) or "like" in селектор

            def click(self, timeout=0):
                if "next" in селектор:
                    лента.переходы += 1
                    лента.номер += 1
                    лента.url = f"https://www.tiktok.com/video/{лента.номер}"
                else:
                    лента.лайки.append(лента.номер)

        return Кнопка()


def _заход_tiktok(лента, лимит_лайков=0):
    from app.services.warmup_activity import ПрогревTikTok

    publisher = type(
        "Публикатор", (), {
            "page": лента,
            "log": __import__("loguru").logger,
            "account": type("Кто", (), {"login": "tt"})(),
            "selectors": {"warmup": {"feed": "https://www.tiktok.com/foryou"}},
            "_paths": lambda self, *k: (
                ["[data-e2e='feed-navigation-next']"] if k[-1] == "next" else ["[data-e2e='like-icon']"]
            ),
            "_dismiss_dialogs": lambda self: None,
            "base_url": "https://www.tiktok.com",
        },
    )()
    заход = ПрогревTikTok(publisher)
    заход._пауза = lambda *a, **k: None
    заход._проверить = lambda где: None
    return заход, заход.провести(лимит_лайков)


def test_tiktok_warmup_pages_through_the_feed(monkeypatch):
    """Ролики листаются кнопкой «дальше», а не открываются по ссылкам.

    Лента TikTok — вертикальный пейджер: ролик начинает играть сам, ссылок на
    отдельные ролики в разметке нет. Инстаграмный заход, собирающий `a[href]`,
    тут не применим вовсе — снято с живой страницы 21.09.2026.
    """
    лента = ЛентаTikTok(роликов=4)

    заход, сводка = _заход_tiktok(лента)

    assert сводка["просмотрено"] == 4
    assert лента.переходы == 3, "между четырьмя роликами три перехода"
    assert сводка["маршрут"] == "foryou"
    assert [вид for вид, *_ in заход.действия].count(WarmupKind.watch) == 4


def test_tiktok_warmup_never_likes_even_with_a_positive_legacy_limit(monkeypatch):
    """Старый лимит не должен снова включить лайки TikTok."""
    monkeypatch.setattr(warmup_activity.random, "random", lambda: 0.0)
    лента = ЛентаTikTok()

    _, сводка = _заход_tiktok(лента, лимит_лайков=2)

    assert сводка["лайков"] == 0
    assert лента.лайки == []


def test_tiktok_warmup_stops_when_the_feed_ends(monkeypatch):
    """Кнопка «дальше» пропала — заход заканчивается, а не падает."""
    лента = ЛентаTikTok()
    monkeypatch.setattr(warmup_activity.ПрогревTikTok, "_следующий", lambda self: False)

    _, сводка = _заход_tiktok(лента)

    assert сводка["просмотрено"] == 1, "после первого ролика листать стало нечем"


def test_tiktok_warmup_spends_ten_minutes_in_feed(monkeypatch):
    """Длительность задаёт время, а не прежний потолок в девять роликов."""
    clock = [0.0]
    monkeypatch.setattr(settings, "tiktok_warmup_minutes_min", 10)
    monkeypatch.setattr(settings, "tiktok_warmup_minutes_max", 10)
    monkeypatch.setattr(warmup_activity.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(warmup_activity.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    лента = ЛентаTikTok(роликов=100)
    лента.evaluate = lambda js: 30.0

    _, сводка = _заход_tiktok(лента)

    assert сводка["длительность_захода"] >= 600
    assert сводка["просмотрено"] > 9
    assert сводка["вытеснен"] is False


def test_tiktok_warmup_yields_to_posting(monkeypatch):
    """Публикация получает браузер через несколько секунд, а не через 15 минут."""
    from app.services import browser_priority

    clock = [0.0]
    requested = [False]

    def sleep(seconds):
        clock[0] += seconds
        if clock[0] >= 4 and not requested[0]:
            browser_priority.posting_started()
            requested[0] = True

    monkeypatch.setattr(warmup_activity.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(warmup_activity.time, "sleep", sleep)
    лента = ЛентаTikTok(роликов=100)
    лента.evaluate = lambda js: 30.0
    try:
        _, сводка = _заход_tiktok(лента)
    finally:
        if requested[0]:
            browser_priority.posting_finished()

    assert сводка["вытеснен"] is True
    assert сводка["длительность_захода"] < 15
    assert лента.переходы == 0


async def test_posting_task_signals_browser_priority():
    """Сигнал виден браузерному потоку, пока выполняется задача публикации."""
    from app.services import browser_priority, tasks

    async def publish():
        assert browser_priority.posting_requested()

    await tasks._run_with_retries("posting", publish, "priority-test", {})
    assert not browser_priority.posting_requested()


# ── Обход берёт все греемые площадки и не бросает после прогрева ────────────


async def test_scan_covers_every_warmed_platform(auth_client, monkeypatch):
    """Обход доходит до TikTok-аккаунтов, а не только до инстаграмных.

    21.09.2026: площадка стояла в запросе обхода отдельно от общего списка —
    третье такое место, пережившее сведение первых двух. Заход для TikTok был
    написан, `греем_площадку` отвечала «да», публикация честно ждала заходов —
    а обход до TikTok-аккаунтов не доходил, и ждать было нечего.
    """
    from app.db.models import Platform

    греемые: list[str] = []

    async def запомнить(account_id):
        async with SessionMaker() as session:
            account = await session.get(Account, account_id)
            греемые.append(account.login)

    monkeypatch.setattr(warmup_activity, "провести_сеанс", запомнить)
    monkeypatch.setattr(warmup_activity, "пора_греть", lambda session, account: _да())

    tt = await _аккаунт(auth_client, "scan_tt")
    await _площадка(tt, Platform.tiktok)

    await warmup_activity.scan_accounts()

    assert греемые == ["scan_tt"], f"обход не дошёл до TikTok-аккаунта: {греемые}"


@pytest.mark.parametrize("platform_name", ["instagram", "tiktok"])
async def test_scan_skips_long_visit_before_scheduled_post(
    auth_client, monkeypatch, platform_name
):
    """За двадцать минут до поста долгий заход не занимает браузер."""
    from app.db.models import Platform, Video

    platform = Platform(platform_name)
    account_id = await _аккаунт(auth_client, f"{platform_name}_post_soon")
    await _площадка(account_id, platform)
    monkeypatch.setattr(settings, "posting_enabled", True)
    monkeypatch.setattr(warmup_activity, "пора_греть", lambda session, account: _да())
    visits = []

    async def visit(account_id):
        visits.append(account_id)

    monkeypatch.setattr(warmup_activity, "провести_сеанс", visit)
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        video = Video(user_id=account.user_id)
        session.add(video)
        await session.flush()
        session.add(Post(
            account_id=account_id,
            video_id=video.id,
            platform=platform,
            scheduled_time=datetime.now(UTC) + timedelta(minutes=10),
            status=PostStatus.scheduled,
        ))
        await session.commit()

    assert await warmup_activity.scan_accounts() == 0
    assert visits == []


async def _да() -> bool:
    return True


async def test_scan_keeps_warming_accounts_that_finished_warmup(auth_client, monkeypatch):
    """Прогрев не заканчивается вместе со статусом.

    Аккаунт, который после прогрева только публикует и больше ничем не занят,
    выглядит ботом яснее любого отпечатка: живой человек и дальше смотрит
    ленту. Поэтому обход берёт активных наравне с прогревающимися.
    """
    from app.db.models import Platform

    греемые: list[str] = []

    async def запомнить(account_id):
        async with SessionMaker() as session:
            account = await session.get(Account, account_id)
            греемые.append(account.login)

    monkeypatch.setattr(warmup_activity, "провести_сеанс", запомнить)
    monkeypatch.setattr(warmup_activity, "пора_греть", lambda session, account: _да())

    account_id = await _аккаунт(auth_client, "scan_active")
    await _площадка(account_id, Platform.instagram)
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        account.status = AccountStatus.active  # прогрев позади
        await session.commit()

    await warmup_activity.scan_accounts()

    assert греемые == ["scan_active"], "активный аккаунт выпал из обхода"


def test_likes_do_not_stop_after_warmup(auth_client):
    """И лайки после прогрева не падают в ноль, а держатся на своём уровне."""
    from datetime import UTC, datetime

    class Кто:
        status = AccountStatus.active
        created_at = datetime.now(UTC)
        id = __import__("uuid").uuid4()

    assert warmup_activity.лимит_лайков(Кто()) == settings.warmup_likes_after
    assert settings.warmup_likes_after > 0
