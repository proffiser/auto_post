"""Публикация не должна застревать в статусе «публикуется».

Разбор 13.09.2026 на проде: 17 публикаций одного аккаунта провисели полтора
дня в статусе `publishing` — без времени публикации, без причины отказа.

Цепочка была такая. У аккаунта `bt2t0n8zbhernandezjeff` не было сохранённой
сессии, публикатор шёл входить логином и паролем, а `/accounts/login/` с
этого адреса отдаёт 429. Playwright бросал `net::ERR_HTTP_RESPONSE_CODE_FAILURE`
— исключение не из иерархии `PublishError`, поэтому обработчик его пропускал.
Задача уходила в ретраи, через четыре попытки сдавалась, и **строку публикации
не трогал никто**: статус так и оставался `publishing`.

Чинить зависшие умел только перезапуск процесса.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.db.base import SessionMaker
from app.db.models import Account, AccountStatus, Platform, Post, PostStatus, PublishVia
from app.services import posting, tasks
from tests.test_posts import make_account, make_ready_project


async def _публикация(client, login: str, *, минут_назад: int = 5) -> tuple[int, str]:
    """Публикация, у которой срок уже наступил."""
    project_id = await make_ready_project(client)
    account_id = await make_account(client, login)
    ответ = await client.post(
        "/posts/schedule",
        json={
            "projectId": project_id,
            "accountId": account_id,
            "scheduledTime": (datetime.now(UTC) - timedelta(minutes=минут_назад)).isoformat(),
        },
    )
    assert ответ.status_code == 201, ответ.text
    return int(ответ.json()["id"]), account_id


async def _пост(post_id: int) -> Post:
    async with SessionMaker() as session:
        return await session.get(Post, post_id)


async def _статус_аккаунта(account_id: str, статус: AccountStatus) -> None:
    async with SessionMaker() as session:
        account = await session.get(Account, __import__("uuid").UUID(account_id))
        account.status = статус
        await session.commit()


# ── Корень: чужое исключение не оставляет публикацию висеть ─────────────────


async def test_raw_browser_error_marks_the_post(auth_client, monkeypatch):
    """`net::ERR_...` доводит публикацию до отказа, а не бросает в «публикуется».

    Ровно то, что случилось на проде: исключение Playwright — не `PublishError`.
    """
    post_id, _ = await _публикация(auth_client, "raw_post_acc")

    async def падать(creds, path, caption):
        raise RuntimeError("Page.goto: net::ERR_HTTP_RESPONSE_CODE_FAILURE")

    monkeypatch.setitem(
        posting.ПУБЛИКАТОРЫ, (PublishVia.browser, Platform.instagram), падать
    )
    monkeypatch.setattr(posting.settings, "posting_enabled", True)
    monkeypatch.setattr(posting.settings, "publish_max_attempts", 1)

    try:
        await posting.publish_post(post_id)
    except Exception:  # noqa: BLE001 — задача сигналит ретраям исключением
        pass

    пост = await _пост(post_id)
    assert пост.status is not PostStatus.publishing, "публикация зависла в «публикуется»"
    assert пост.status is PostStatus.failed
    assert "ERR_HTTP_RESPONSE_CODE_FAILURE" in (пост.error_message or "")


# ── Аккаунт на паузе ────────────────────────────────────────────────────────


async def test_paused_account_is_not_published_to(auth_client, monkeypatch):
    """На паузе не публикуем — и говорим, почему, а не откладываем молча."""
    post_id, account_id = await _публикация(auth_client, "paused_post_acc")
    await _статус_аккаунта(account_id, AccountStatus.paused)
    monkeypatch.setattr(posting.settings, "posting_enabled", True)

    звали: list[str] = []

    async def публиковать(creds, path, caption):
        звали.append("публикация")
        raise AssertionError("до публикатора доходить не должно")

    monkeypatch.setitem(
        posting.ПУБЛИКАТОРЫ, (PublishVia.browser, Platform.instagram), публиковать
    )

    try:
        await posting.publish_post(post_id)
    except Exception:  # noqa: BLE001 — терминальный отказ сигналится исключением
        pass

    пост = await _пост(post_id)
    assert звали == [], "публикатор не должен был запускаться"
    assert пост.status is PostStatus.failed
    assert "паузе" in (пост.error_message or "").lower()


# ── Восстановление брошенных ────────────────────────────────────────────────


async def test_startup_recovery_returns_everything(auth_client):
    """При старте возвращаем в очередь всё: выполняться ещё ничего не может."""
    post_id, _ = await _публикация(auth_client, "recover_acc")
    async with SessionMaker() as session:
        пост = await session.get(Post, post_id)
        пост.status = PostStatus.publishing
        await session.commit()

    await posting.recover_stuck_posts()

    assert (await _пост(post_id)).status is PostStatus.scheduled


async def test_periodic_recovery_picks_up_abandoned(auth_client):
    """Периодический проход подбирает брошенное без перезапуска процесса."""
    post_id, _ = await _публикация(auth_client, "abandoned_acc")
    async with SessionMaker() as session:
        пост = await session.get(Post, post_id)
        пост.status = PostStatus.publishing
        await session.commit()

    await posting.recover_stuck_posts(при_старте=False)

    assert (await _пост(post_id)).status is PostStatus.scheduled


async def test_periodic_recovery_does_not_touch_a_live_attempt(auth_client, monkeypatch):
    """Живую попытку не отбираем: её задача сейчас крутится."""
    post_id, _ = await _публикация(auth_client, "live_acc")
    async with SessionMaker() as session:
        пост = await session.get(Post, post_id)
        пост.status = PostStatus.publishing
        await session.commit()

    monkeypatch.setattr(
        tasks, "выполняется", lambda name, **params: params.get("post_id") == post_id
    )

    await posting.recover_stuck_posts(при_старте=False)

    assert (await _пост(post_id)).status is PostStatus.publishing, "отобрали живую попытку"


async def test_recovery_keeps_the_attempt_counter(auth_client):
    """Счётчик попыток не обнуляем — иначе публикация ходила бы по кругу вечно."""
    post_id, _ = await _публикация(auth_client, "attempts_acc")
    async with SessionMaker() as session:
        пост = await session.get(Post, post_id)
        пост.status = PostStatus.publishing
        пост.attempts = 2
        await session.commit()

    await posting.recover_stuck_posts()

    пост = await _пост(post_id)
    assert пост.attempts == 2


async def test_recovery_is_silent_when_nothing_is_stuck(auth_client):
    """Ничего не зависло — ничего не трогаем и не шумим в журнале."""
    post_id, _ = await _публикация(auth_client, "clean_acc")

    await posting.recover_stuck_posts(при_старте=False)

    assert (await _пост(post_id)).status is PostStatus.scheduled


async def test_running_helper_reports_the_truth():
    """Помощник различает выполняющуюся задачу и завершённую."""
    assert tasks.выполняется("posting", post_id=999999) is False

    async def долго(post_id: int) -> None:
        # Параметр обязателен: `enqueue` передаёт его в обработчик, и без него
        # задача падает на TypeError и уходит в ретраи вместо завершения.
        import asyncio

        await asyncio.sleep(0.3)

    tasks._handlers["проверка"] = долго
    try:
        assert await tasks.enqueue("проверка", post_id=1) is True
        assert tasks.выполняется("проверка", post_id=1) is True
        await tasks.wait_idle(timeout=5)
        assert tasks.выполняется("проверка", post_id=1) is False
    finally:
        tasks._handlers.pop("проверка", None)


# ── Потолок длительности ────────────────────────────────────────────────────


async def test_too_long_video_is_refused_before_the_browser(auth_client, monkeypatch):
    """Ролик длиннее потолка площадки не отправляем вовсе.

    Проверка остаётся: гонять в браузер то, чего площадка заведомо не примет,
    незачем — повторы ролик короче не делают. Изменилось само число, см.
    `test_ceilings_are_platform_numbers`.
    """
    from app.db.models import Platform, Video

    post_id, _ = await _публикация(auth_client, "too_long_acc")
    async with SessionMaker() as session:
        пост = await session.get(Post, post_id)
        видео = await session.get(Video, пост.video_id)
        видео.duration_sec = 1000.0
        await session.commit()

    monkeypatch.setattr(posting.settings, "posting_enabled", True)
    звали: list[str] = []

    async def публиковать(creds, path, caption):
        звали.append("браузер")
        raise AssertionError("до браузера доходить не должно")

    monkeypatch.setitem(posting.ПУБЛИКАТОРЫ, (PublishVia.browser, Platform.instagram), публиковать)

    try:
        await posting.publish_post(post_id)
    except Exception:  # noqa: BLE001 — терминальный отказ сигналится исключением
        pass

    пост = await _пост(post_id)
    assert звали == [], "браузер запускать не должны были"
    assert пост.status is PostStatus.failed
    assert "1000" in (пост.error_message or "")
    assert "900" in (пост.error_message or ""), "в отказе должен быть потолок"


async def test_four_minute_video_goes_to_the_browser(auth_client, monkeypatch):
    """Четырёхминутный ролик больше не отсекается.

    Трёхминутный порог был нашей выдумкой: он выведен из одного отказа
    14.09.2026, пришедшего без указания причины. 17.09.2026 через официальный
    API площадки опубликовались ролики на 191 и 242 секунды — значит площадка
    такие принимает, а из-за выдуманного порога 21 готовый ролик из 30 не
    выходил вовсе.
    """
    from app.db.models import Platform, Video

    post_id, _ = await _публикация(auth_client, "four_min_acc")
    async with SessionMaker() as session:
        пост = await session.get(Post, post_id)
        видео = await session.get(Video, пост.video_id)
        видео.duration_sec = 244.0
        await session.commit()

    monkeypatch.setattr(posting.settings, "posting_enabled", True)
    дошли: list[str] = []

    async def публиковать(creds, path, caption):
        дошли.append("браузер")
        raise RuntimeError("дальше не идём, проверка пройдена")

    monkeypatch.setitem(posting.ПУБЛИКАТОРЫ, (PublishVia.browser, Platform.instagram), публиковать)

    try:
        await posting.publish_post(post_id)
    except Exception:  # noqa: BLE001
        pass

    assert дошли == ["браузер"], "ролик на 244 секунды отсекли, хотя площадка их принимает"


async def test_tiktok_allows_longer_videos(auth_client, monkeypatch):
    """У TikTok потолок десять минут — четырёхминутный ролик проходит."""
    from app.db.models import Account, Platform, Video

    post_id, account_id = await _публикация(auth_client, "tt_long_acc")
    async with SessionMaker() as session:
        account = await session.get(Account, __import__("uuid").UUID(account_id))
        account.platform = Platform.tiktok
        пост = await session.get(Post, post_id)
        пост.platform = Platform.tiktok
        видео = await session.get(Video, пост.video_id)
        видео.duration_sec = 244.0
        await session.commit()

    monkeypatch.setattr(posting.settings, "posting_enabled", True)
    дошли: list[str] = []

    async def публиковать(creds, path, caption):
        дошли.append("браузер")
        raise RuntimeError("дальше не идём, проверка пройдена")

    monkeypatch.setitem(posting.ПУБЛИКАТОРЫ, (PublishVia.browser, Platform.tiktok), публиковать)

    try:
        await posting.publish_post(post_id)
    except Exception:  # noqa: BLE001
        pass

    assert дошли == ["браузер"], "TikTok должен был пропустить ролик по длине"


def test_ceilings_are_platform_numbers():
    """Потолки — числа площадок, а не наши догадки.

    У Instagram Reels это 15 минут, у TikTok — 10. Прежние 180 секунд были
    выведены из одного отказа без указания причины и опровергнуты живой
    публикацией роликов на 191 и 242 секунды.
    """
    from app.db.models import Platform

    assert posting.ПОТОЛОК_ДЛИТЕЛЬНОСТИ[Platform.instagram] == 900.0
    assert posting.ПОТОЛОК_ДЛИТЕЛЬНОСТИ[Platform.tiktok] == 600.0
    assert posting.ПОТОЛОК_ДЛИТЕЛЬНОСТИ[Platform.instagram] > 242.0, (
        "ролик на 242 секунды площадка приняла — потолок не должен его отсекать"
    )
    assert posting.ПОРОГ_ОХВАТА < posting.ПОТОЛОК_ДЛИТЕЛЬНОСТИ[Platform.instagram]
