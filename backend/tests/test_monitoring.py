"""Проверка аккаунтов и пассивный сигнал теневого бана (ТЗ 4.1-4.3).

Браузер подменён: проверяется, что задача делает со статусами, очередью и
уведомлениями. Настоящий Playwright для чтения профиля — в test_publisher.py.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import Account, AccountStatus, Notification, Platform, Post, PostStatus
from app.services import monitoring, tasks
from app.services.monitoring import reach_verdict
from app.services.publisher import ErrorKind, PublishError
from tests.test_posts import make_account, make_ready_project


@pytest.fixture(autouse=True)
def monitoring_enabled(monkeypatch):
    monkeypatch.setattr(settings, "monitoring_enabled", True)


def checker_returning(followers: int | None = 12345, available: bool = True):
    async def fake(account):
        fake.calls.append(account.login)
        return (
            {"available": available, "followers": followers},
            # Со значением: кука без него — это погашенная кука, и
            # сохранять такую нельзя (см. tests/test_session_survival.py).
            {"cookies": [{"name": "sessionid", "value": "живая"}]},
        )

    fake.calls = []
    return fake


def checker_failing(kind: ErrorKind, message: str = "сбой"):
    async def fake(account):
        raise PublishError(kind, message)

    return fake


async def activate(account_id: str, status: AccountStatus = AccountStatus.active) -> None:
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.status = status
        await session.commit()


async def seed_published_posts(client, account_id: str, views: list[int]) -> None:
    """Опубликованные ролики с заданным охватом, от старых к свежим."""
    project_id = await make_ready_project(client)
    now = datetime.now(UTC)
    async with SessionMaker() as session:
        for index, value in enumerate(views):
            session.add(
                Post(
                    account_id=UUID(account_id),
                    video_id=int(project_id),
                    caption="Опубликовано",
                    scheduled_time=now - timedelta(days=len(views) - index),
                    actual_time=now - timedelta(days=len(views) - index),
                    status=PostStatus.published,
                    post_url=f"https://www.instagram.com/reel/P{index}/",
                    stats_json={"views": value, "likes": 0, "comments": 0, "shares": 0},
                )
            )
        await session.commit()


async def notifications() -> list[Notification]:
    """Уведомления мониторинга: они всегда привязаны к аккаунту, в отличие от
    сообщений монтажа, которые сыплются при подготовке проекта."""
    async with SessionMaker() as session:
        return list(
            await session.scalars(
                select(Notification).where(Notification.account_id.is_not(None))
            )
        )


# ── Проверка входа ──────────────────────────────────────────────────────────


async def test_successful_check_updates_account(auth_client, monkeypatch):
    checker = checker_returning(followers=12345)
    monkeypatch.setitem(monitoring.ПРОВЕРЯЮЩИЕ, Platform.instagram, checker)
    account_id = await make_account(auth_client)
    await activate(account_id)

    await monitoring.check_account_task(account_id)

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))

    assert account.status is AccountStatus.active
    assert account.followers == 12345
    assert account.last_check is not None
    assert account.session_data["cookies"][0]["name"] == "sessionid"
    assert checker.calls == ["history_bot"]


async def test_disabled_account_is_banned_and_queue_moves(auth_client, monkeypatch):
    monkeypatch.setitem(
        monitoring.ПРОВЕРЯЮЩИЕ, Platform.instagram, checker_failing(ErrorKind.banned, "аккаунт отключён")
    )
    account_id = await make_account(auth_client, "history_world")
    spare_id = await make_account(auth_client, "history_spare")
    await activate(account_id)
    await activate(spare_id)
    project_id = await make_ready_project(auth_client)
    scheduled = await auth_client.post(
        "/posts/schedule",
        json={
            "projectId": project_id,
            "accountId": account_id,
            "scheduledTime": (datetime.now(UTC) + timedelta(hours=3)).isoformat(),
        },
    )
    post_id = scheduled.json()["id"]

    await monitoring.check_account_task(account_id)

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        post = await session.get(Post, int(post_id))

    assert account.status is AccountStatus.banned
    assert str(post.account_id) == spare_id
    assert any("заблокирован" in item.title for item in await notifications())


async def test_challenge_pauses_account(auth_client, monkeypatch):
    """Чекпоинт держит площадка: туда нельзя ни публикацией, ни прогревом.

    ТЗ говорит «не удалась авторизация → banned», но капча — не бан: аккаунт
    снимается с линии до вмешательства владельца.
    """
    monkeypatch.setitem(
        monitoring.ПРОВЕРЯЮЩИЕ,
        Platform.instagram,
        checker_failing(ErrorKind.challenge, "нужно подтверждение личности"),
    )
    account_id = await make_account(auth_client)
    await activate(account_id)

    await monitoring.check_account_task(account_id)

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))

    assert account.status is AccountStatus.paused
    assert any("паузе" in item.title for item in await notifications())


async def test_dead_session_does_not_pause_the_account(auth_client, monkeypatch):
    """Мёртвая сессия — не повод снимать аккаунт с линии.

    Проверка ходит только по сохранённой сессии, пароля не вводит намеренно.
    Значит её «сессии нет» отвечает про сессию, а не про аккаунт: у публикации
    свой вход. 15.09.2026 `narezushki` сняли с линии в 00:37, а в 10:20
    публикатор спокойно вошёл и дошёл до загрузки файла.
    """
    monkeypatch.setitem(
        monitoring.ПРОВЕРЯЮЩИЕ,
        Platform.instagram,
        checker_failing(ErrorKind.auth, "Сохранённой сессии нет"),
    )
    account_id = await make_account(auth_client)
    await activate(account_id)

    await monitoring.check_account_task(account_id)

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))

    assert account.status is AccountStatus.active, "аккаунт сняли с линии зря"
    сообщения = await notifications()
    assert not any("паузе" in item.title for item in сообщения)
    assert any("ручной вход" in item.title.lower() for item in сообщения), (
        "человеку всё равно надо сказать, что сессию пора обновить"
    )


async def test_the_same_complaint_is_not_repeated_every_check(auth_client, monkeypatch):
    """Одна и та же жалоба раз в сутки, а не каждые шесть часов.

    Аккаунт с мёртвой сессией теперь остаётся в работе — значит проверка
    натыкается на неё снова и снова.
    """
    monkeypatch.setitem(
        monitoring.ПРОВЕРЯЮЩИЕ,
        Platform.instagram,
        checker_failing(ErrorKind.auth, "Сохранённой сессии нет"),
    )
    account_id = await make_account(auth_client)
    await activate(account_id)

    await monitoring.check_account_task(account_id)
    await monitoring.check_account_task(account_id)
    await monitoring.check_account_task(account_id)

    сообщения = [i for i in await notifications() if "ручной вход" in i.title.lower()]
    assert len(сообщения) == 1, f"уведомлений {len(сообщения)}, а проверок было три"


async def test_network_problem_keeps_status_and_retries(auth_client, monkeypatch):
    monkeypatch.setitem(
        monitoring.ПРОВЕРЯЮЩИЕ, Platform.instagram, checker_failing(ErrorKind.timeout, "не ответил")
    )
    account_id = await make_account(auth_client)
    await activate(account_id)

    with pytest.raises(RuntimeError) as info:
        await monitoring.check_account_task(account_id)
    assert not isinstance(info.value, tasks.TerminalTaskError)

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))

    assert account.status is AccountStatus.active
    assert await notifications() == []


async def test_unavailable_profile_does_not_change_status(auth_client, monkeypatch):
    """Вход прошёл, а профиль не отдался — ждём следующей проверки."""
    monkeypatch.setitem(monitoring.ПРОВЕРЯЮЩИЕ, Platform.instagram, checker_returning(available=False))
    account_id = await make_account(auth_client)
    await activate(account_id)

    await monitoring.check_account_task(account_id)

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))

    assert account.status is AccountStatus.active
    assert account.last_check is not None


# ── Теневой бан ─────────────────────────────────────────────────────────────


async def test_reach_drop_marks_shadow_ban(auth_client, monkeypatch):
    monkeypatch.setitem(monitoring.ПРОВЕРЯЮЩИЕ, Platform.instagram, checker_returning())
    account_id = await make_account(auth_client, "history_world")
    spare_id = await make_account(auth_client, "history_spare")
    await activate(account_id)
    await activate(spare_id)
    # Старые ролики набирали тысячи, свежие — десятки.
    await seed_published_posts(auth_client, account_id, [5000, 4800, 5200, 60, 40, 55])

    await monitoring.check_account_task(account_id)

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))

    assert account.status is AccountStatus.shadow_banned
    assert any("теневой бан" in item.title.lower() for item in await notifications())


async def test_reach_recovery_returns_account(auth_client, monkeypatch):
    monkeypatch.setitem(monitoring.ПРОВЕРЯЮЩИЕ, Platform.instagram, checker_returning())
    account_id = await make_account(auth_client)
    await activate(account_id, AccountStatus.shadow_banned)
    await seed_published_posts(auth_client, account_id, [5000, 4800, 5200, 5100, 4900, 5300])

    await monitoring.check_account_task(account_id)

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))

    assert account.status is AccountStatus.active
    assert any("восстановил" in item.title.lower() for item in await notifications())


async def test_thin_history_gives_no_verdict(auth_client, monkeypatch):
    monkeypatch.setitem(monitoring.ПРОВЕРЯЮЩИЕ, Platform.instagram, checker_returning())
    account_id = await make_account(auth_client)
    await activate(account_id)
    await seed_published_posts(auth_client, account_id, [5000, 10])

    await monitoring.check_account_task(account_id)

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))

    assert account.status is AccountStatus.active
    assert await notifications() == []


@pytest.mark.parametrize(
    ("views", "expected"),
    [
        ([50, 40, 60, 5000, 4800, 5200], True),      # свежие просели
        ([5000, 4900, 5100, 5000, 4800, 5200], False),  # охват в норме
        ([5000, 10], None),                          # данных мало
        ([5, 4, 6, 8, 7, 9], None),                  # база слишком низкая
        ([2500, 2400, 2600, 5000, 4800, 5200], None),  # промежуточная зона
    ],
)
def test_reach_verdict(views, expected):
    assert reach_verdict(views) is expected


# ── Аккаунт, который не работал никогда ─────────────────────────────────────
#
# Правило про просадку ловит только «был хороший, стал плохой»: ему нужно шесть
# публикаций со статистикой и база охвата выше сотни просмотров. Купленный
# аккаунт, которого площадка режет с первого дня, такой истории не наберёт
# никогда — и оставался активным, продолжая получать очередь.
#
# `Juliana.Kate3`, сентябрь 2026: семь роликов в студии, у всех ноль просмотров,
# публичных ссылок нет. По прежним меркам аккаунт был здоров. Причём его ролики в
# выборку правила не попадали вовсе — оно смотрит только на `published` со
# статистикой, а невыпущенные уходят в `pending_review` и дальше в `failed`.


def судьба(*, принят=True, вышел=False, просмотры=None, возраст=10.0):
    return monitoring.Судьба(
        принят=принят, вышел=вышел, просмотры=просмотры, возраст_ч=возраст
    )


def test_ролики_приняли_и_не_выпустили():
    вердикт, причина = monitoring.приговор([судьба()] * 3, [])

    assert вердикт is True
    assert "не выпустила" in причина, "человеку нужно знать, что искать в студии"


def test_низкий_охват_нового_аккаунта_не_доказывает_бан():
    ролики = [судьба(вышел=True, просмотры=views) for views in (2, 0, 0)]

    assert monitoring.приговор(ролики, [2, 0, 0])[0] is None


def test_свежие_нули_ещё_не_приговор():
    """У рилса просмотры появляются за минуты, но сборщик статистики ходит не
    сразу, а публикация получает пустую статистику уже при выходе. Судить по
    такому нулю — значит банить каждый только что вышедший ролик."""
    свежий = судьба(вышел=True, просмотры=0, возраст=1.0)

    assert monitoring.приговор([свежий] * 3, [0, 0, 0])[0] is None


def test_сбой_загрузки_не_считается_теневым_баном():
    """При сбое у нас `actual_time` не ставится вовсе: площадка файла не видела.
    Считать такое признаком — значит объявить забаненными все аккаунты разом,
    стоит упасть прокси или ffmpeg.
    """
    assert monitoring.приговор([судьба(принят=False)] * 3, [])[0] is None


def test_одного_невышедшего_мало():
    """Разовый отказ бывает и у здорового аккаунта. Признак — это череда."""
    смешанные = [судьба(), судьба(вышел=True, просмотры=300), судьба()]

    assert monitoring.приговор(смешанные, [300])[0] is None


def test_пустая_история_ничего_не_значит():
    assert monitoring.приговор([], [])[0] is None


def test_живой_ролик_возвращает_аккаунт_без_истории():
    """Без этого аккаунт не смог бы выйти из теневого бана: правило про просадку
    на короткой истории молчит навсегда, а новых шести публикаций у снятого с
    расписания аккаунта не появится.
    """
    вердикт, причина = monitoring.приговор([судьба(вышел=True, просмотры=300)], [300])

    assert вердикт is False
    assert причина == ""


def test_просадка_проверяется_последней():
    """Правила идут от непоправимого к относительному: о невышедших роликах можно
    судить с первой публикации, о просадке — только имея историю."""
    живой = судьба(вышел=True, просмотры=50)

    вердикт, причина = monitoring.приговор(
        [живой] * 3, [50, 40, 60, 5000, 4800, 5200]
    )

    assert вердикт is True
    assert "охват" in причина


async def seed_невышедшие(client, account_id: str, сколько: int) -> None:
    """Публикации, которые площадка приняла и не выпустила.

    Ровно то, что остаётся после `confirm_pending_posts`: файл ушёл
    (`actual_time` есть), публичной страницы нет, через сутки статус `failed`.
    """
    project_id = await make_ready_project(client)
    now = datetime.now(UTC)
    async with SessionMaker() as session:
        for индекс in range(сколько):
            session.add(
                Post(
                    account_id=UUID(account_id),
                    video_id=int(project_id),
                    caption="Не вышло",
                    scheduled_time=now - timedelta(days=сколько - индекс),
                    actual_time=now - timedelta(days=сколько - индекс),
                    status=PostStatus.failed,
                    post_url=None,
                    error_message=(
                        "Площадка приняла файл, но за сутки так и не выпустила ролик."
                    ),
                )
            )
        await session.commit()


async def test_аккаунт_у_которого_ролики_не_выходят_снимается_с_расписания(
    auth_client, monkeypatch
):
    """Сквозная проверка случая `Juliana.Kate3`."""
    monkeypatch.setitem(monitoring.ПРОВЕРЯЮЩИЕ, Platform.instagram, checker_returning())
    account_id = await make_account(auth_client)
    await activate(account_id)
    await seed_невышедшие(auth_client, account_id, 3)

    await monitoring.check_account_task(account_id)

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))

    assert account.status is AccountStatus.shadow_banned, (
        "аккаунт, не выпустивший ни одного ролика, оставался активным и "
        "продолжал получать очередь"
    )
    письма = await notifications()
    assert any("теневой бан" in item.title.lower() for item in письма)
    assert any("не выпустила" in item.body for item in письма), (
        "уведомление обязано назвать причину: иначе человек пойдёт искать "
        "просадку охвата, которой нет"
    )


async def test_упавшая_загрузка_аккаунт_не_трогает(auth_client, monkeypatch):
    """Те же три отказа, но файл до площадки не дошёл — это наша беда, не её."""
    monkeypatch.setitem(monitoring.ПРОВЕРЯЮЩИЕ, Platform.instagram, checker_returning())
    account_id = await make_account(auth_client)
    await activate(account_id)
    project_id = await make_ready_project(auth_client)
    now = datetime.now(UTC)
    async with SessionMaker() as session:
        for индекс in range(3):
            session.add(
                Post(
                    account_id=UUID(account_id),
                    video_id=int(project_id),
                    caption="Упало",
                    scheduled_time=now - timedelta(days=3 - индекс),
                    actual_time=None,
                    status=PostStatus.failed,
                    error_message="Прокси не отвечает",
                )
            )
        await session.commit()

    await monitoring.check_account_task(account_id)

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))

    assert account.status is AccountStatus.active
    assert await notifications() == []


async def test_приговор_не_объявляет_здоровым_без_просьбы(auth_client):
    """`лечить=False` — только разобраться с подозрением.

    Так зовёт подтверждение публикаций: оно знает ровно один признак и браузером
    не ходило, так что говорить «всё хорошо» не вправе. Проверка аккаунта —
    вправе: она только что прочитала профиль, и для нового аккаунта это и есть
    выход на линию.
    """
    account_id = await make_account(auth_client)
    await seed_published_posts(auth_client, account_id, [300, 320])

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        было = account.status
        await monitoring.применить_приговор(
            session, account, account.user_id, лечить=False
        )
        без_лечения = account.status
        await monitoring.применить_приговор(session, account, account.user_id)
        с_лечением = account.status
        await session.commit()

    assert было is AccountStatus.warming_up
    assert без_лечения is AccountStatus.warming_up, "объявил здоровым, хотя не просили"
    assert с_лечением is AccountStatus.active


@pytest.mark.parametrize("статус", [AccountStatus.banned, AccountStatus.paused])
async def test_приговор_не_перебивает_бан_и_паузу(auth_client, статус):
    """`banned` — решение площадки, `paused` — след чекпоинта или капчи. Оба
    поставлены по причине, которой приговор не знает."""
    account_id = await make_account(auth_client)
    await activate(account_id, статус)
    await seed_невышедшие(auth_client, account_id, 3)

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        вердикт = await monitoring.применить_приговор(
            session, account, account.user_id
        )
        стало = account.status
        await session.commit()

    assert вердикт is None
    assert стало is статус


# ── Постановка проверок ─────────────────────────────────────────────────────


async def test_scheduler_job_checks_only_working_accounts(auth_client, monkeypatch):
    checker = checker_returning()
    monkeypatch.setitem(monitoring.ПРОВЕРЯЮЩИЕ, Platform.instagram, checker)
    active_id = await make_account(auth_client, "history_active")
    paused_id = await make_account(auth_client, "history_paused")
    await activate(active_id)
    await activate(paused_id, AccountStatus.paused)

    await monitoring.check_all_accounts()
    await tasks.wait_idle(timeout=10)

    # Аккаунт на паузе не трогаем: его остановил чекпоинт, и повторный
    # автоматический вход только усугубит положение.
    assert checker.calls == ["history_active"]


async def test_job_does_nothing_while_monitoring_is_off(auth_client, monkeypatch):
    checker = checker_returning()
    monkeypatch.setitem(monitoring.ПРОВЕРЯЮЩИЕ, Platform.instagram, checker)
    monkeypatch.setattr(settings, "monitoring_enabled", False)
    account_id = await make_account(auth_client)
    await activate(account_id)

    await monitoring.check_all_accounts()
    await tasks.wait_idle(timeout=5)

    assert checker.calls == []


# ── Проверка идёт на свою площадку ──────────────────────────────────────────


async def _на_площадку(account_id: str, platform: Platform) -> None:
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.platform = platform
        await session.commit()


async def test_tiktok_account_is_checked_by_the_tiktok_checker(auth_client, monkeypatch):
    """TikTok-аккаунт проверяет тиктоковский проверяющий, а не инстаграмный.

    15.09.2026: проверяющий был один, инстаграмный, и звался для аккаунта
    любой площадки. TikTok-аккаунт уходил со своими куками на instagram.com,
    там его не узнавали, и каждые шесть часов рабочий аккаунт отправлялся на
    паузу с приговором «сессия отвергнута площадкой». `5x4esxblgdtioputs` в
    тот день опубликовал ролик в 10:00 и был объявлен мёртвым в 12:36.
    """
    инстаграмный = checker_returning()
    тиктоковый = checker_returning(followers=777)
    monkeypatch.setitem(monitoring.ПРОВЕРЯЮЩИЕ, Platform.instagram, инстаграмный)
    monkeypatch.setitem(monitoring.ПРОВЕРЯЮЩИЕ, Platform.tiktok, тиктоковый)

    account_id = await make_account(auth_client, "tt_checked")
    await _на_площадку(account_id, Platform.tiktok)
    await activate(account_id)

    await monitoring.check_account_task(account_id)

    assert инстаграмный.calls == [], "TikTok-аккаунт ушёл к инстаграмному проверяющему"
    assert тиктоковый.calls == ["tt_checked"]

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        assert account.status is AccountStatus.active
        assert account.followers == 777


async def test_unknown_platform_is_skipped_instead_of_paused(auth_client, monkeypatch):
    """Площадка без своего проверяющего — пропуск, а не пауза.

    Чужой проверяющий отвечает не «не знаю», а ложным отказом, и уводит
    рабочий аккаунт с линии. Молчание тут безопаснее выдумки.
    """
    инстаграмный = checker_returning()
    monkeypatch.setitem(monitoring.ПРОВЕРЯЮЩИЕ, Platform.instagram, инстаграмный)
    monkeypatch.delitem(monitoring.ПРОВЕРЯЮЩИЕ, Platform.tiktok)

    account_id = await make_account(auth_client, "tt_unknown")
    await _на_площадку(account_id, Platform.tiktok)
    await activate(account_id)

    await monitoring.check_account_task(account_id)

    assert инстаграмный.calls == []
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        assert account.status is AccountStatus.active, "аккаунт сняли с линии наугад"
    assert await notifications() == [], "пугать уведомлением было не за что"


def test_every_platform_has_its_own_checker():
    """У каждой площадки свой проверяющий — и это разные функции."""
    проверяющие = monitoring.ПРОВЕРЯЮЩИЕ
    assert set(проверяющие) == set(Platform), "площадка осталась без проверки"
    assert len(set(проверяющие.values())) == len(проверяющие), (
        "две площадки делят одного проверяющего — ровно та поломка, что была"
    )


# ── Живую сессию не затираем ────────────────────────────────────────────────


async def test_degraded_snapshot_does_not_wipe_a_live_session(auth_client, monkeypatch):
    """Проверка вернула обломки — в базе остаётся прежняя живая сессия.

    21.09.2026: писали снимок без разбора, а снимок пустым не бывает — в нём
    всегда есть гостевые куки. Стоило площадке сбросить вход, и поверх живой
    сессии ложились обломки; дальше всё видело «сессии нет», и лечил только
    ручной вход. У `sfjbctyiewa` в базе так и осталось 11 кук без `sessionid`.
    """
    from app.db.models import Account

    живая = {"cookies": [{"name": "sessionid", "value": "живая"}]}
    обломки = {"cookies": [{"name": "csrftoken", "value": "x"}, {"name": "mid", "value": "y"}]}

    async def гость(account):
        return {"available": True, "followers": 10}, обломки

    monkeypatch.setitem(monitoring.ПРОВЕРЯЮЩИЕ, Platform.instagram, гость)
    account_id = await make_account(auth_client, "keep_session")
    await activate(account_id)
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.session_data = живая
        await session.commit()

    await monitoring.check_account_task(account_id)

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
    assert account.session_data == живая, "живую сессию затёрли обломками"


async def test_fresh_snapshot_replaces_the_old_one(auth_client, monkeypatch):
    """А годный снимок по-прежнему обновляет сессию — иначе она бы устаревала."""
    from app.db.models import Account

    старая = {"cookies": [{"name": "sessionid", "value": "старая"}]}
    новая = {"cookies": [{"name": "sessionid", "value": "новая"}]}

    async def свежий(account):
        return {"available": True, "followers": 10}, новая

    monkeypatch.setitem(monitoring.ПРОВЕРЯЮЩИЕ, Platform.instagram, свежий)
    account_id = await make_account(auth_client, "refresh_session")
    await activate(account_id)
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.session_data = старая
        await session.commit()

    await monitoring.check_account_task(account_id)

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
    assert account.session_data == новая
