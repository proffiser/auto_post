"""Задача публикации: статусы, реакции на сбои и ротация (ТЗ 3.3, 4.2).

Браузер здесь подменён: проверяется то, что вокруг него — что происходит с
публикацией, аккаунтом и очередью группы при каждом исходе. Сам Playwright
гоняется в tests/test_publisher.py.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import Account, AccountStatus, Notification, Post, PostStatus, PublishVia
from app.services import posting, rotation, tasks
from app.services.publisher import ErrorKind, PublishError, PublishResult
from tests.test_posts import make_account, make_ready_project


@pytest.fixture(autouse=True)
def posting_enabled(monkeypatch):
    monkeypatch.setattr(settings, "posting_enabled", True)


async def schedule(client, project_id: str, account_id: str, minutes: int = -1) -> str:
    """Публикация с наступившим сроком — как её увидит сканер."""
    response = await client.post(
        "/posts/schedule",
        json={
            "projectId": project_id,
            "accountId": account_id,
            "scheduledTime": (datetime.now(UTC) + timedelta(minutes=minutes)).isoformat(),
        },
    )
    return response.json()["id"]


def publisher_returning(url: str = "https://www.instagram.com/reel/ABC/", recovered: bool = False):
    async def fake(account, video_path, caption):
        fake.calls.append({"login": account.login, "caption": caption, "path": video_path})
        return PublishResult(post_url=url, recovered=recovered), {
            # Со значением: кука без него — погашенная, такую не сохраняем.
            "cookies": [{"name": "sessionid", "value": "живая"}]
        }

    fake.calls = []
    return fake


def publisher_failing(kind: ErrorKind, message: str = "сбой"):
    async def fake(account, video_path, caption):
        raise PublishError(kind, message)

    return fake


async def prepare(client, monkeypatch, publisher) -> tuple[str, str, str]:
    """Готовый проект, аккаунт и наступившая публикация."""
    monkeypatch.setattr(posting, "publish", publisher)
    project_id = await make_ready_project(client)
    account_id = await make_account(client, "history_world")
    post_id = await schedule(client, project_id, account_id)
    return project_id, account_id, post_id


async def test_successful_publication(auth_client, monkeypatch):
    publisher = publisher_returning()
    _, account_id, post_id = await prepare(auth_client, monkeypatch, publisher)

    await posting.publish_post(int(post_id))

    async with SessionMaker() as session:
        post = await session.get(Post, int(post_id))
        account = await session.get(Account, UUID(account_id))

    assert post.status is PostStatus.published
    assert post.post_url == "https://www.instagram.com/reel/ABC/"
    assert post.actual_time is not None
    assert post.attempts == 1
    assert post.stats_json == {"views": 0, "likes": 0, "comments": 0, "shares": 0}
    # Прогрев закрывается по сроку, а не по первой публикации (ТЗ 6.4):
    # смысл ограничения в том, чтобы темп нарастал постепенно.
    assert account.status is AccountStatus.warming_up
    assert account.session_data["cookies"][0]["name"] == "sessionid"
    assert publisher.calls[0]["login"] == "history_world"


async def test_caption_and_file_reach_the_publisher(auth_client, monkeypatch):
    publisher = publisher_returning()
    _, _, post_id = await prepare(auth_client, monkeypatch, publisher)

    await posting.publish_post(int(post_id))

    call = publisher.calls[0]
    assert call["path"].exists()
    assert "#факты" in call["caption"]


async def test_published_post_is_not_sent_twice(auth_client, monkeypatch):
    publisher = publisher_returning()
    _, _, post_id = await prepare(auth_client, monkeypatch, publisher)

    await posting.publish_post(int(post_id))
    await posting.publish_post(int(post_id))

    assert len(publisher.calls) == 1


async def test_mobile_retry_respects_reschedule_and_failure(auth_client, monkeypatch):
    from app.db.models import Platform

    publisher = publisher_returning("https://www.tiktok.com/@bot/video/7412345678901234567")
    _, account_id, post_id = await prepare(auth_client, monkeypatch, publisher)
    monkeypatch.setitem(posting.ПУБЛИКАТОРЫ, (PublishVia.vmos, Platform.tiktok), publisher)
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.platform = Platform.tiktok
        account.publish_via = PublishVia.vmos
        account.vmos_pad_code = "PAD-MOBILE-RETRY"
        post = await session.get(Post, int(post_id))
        post.attempts = 1
        post.scheduled_time = datetime.now(UTC) + timedelta(minutes=30)
        await session.commit()

    await posting.publish_post(int(post_id))
    async with SessionMaker() as session:
        post = await session.get(Post, int(post_id))
        assert post.status is PostStatus.scheduled
        assert post.attempts == 1
        post.status = PostStatus.failed
        await session.commit()
    await posting.publish_post(int(post_id))
    assert publisher.calls == []


async def test_warmup_deferral_explains_schedule_once(auth_client, monkeypatch):
    publisher = publisher_returning()
    _, _, post_id = await prepare(auth_client, monkeypatch, publisher)
    monkeypatch.setattr(settings, "warmup_sessions_before_post", 2)
    monkeypatch.setattr(posting.warmup_activity, "готов_публиковать",
                        AsyncMock(return_value=False))
    monkeypatch.setattr(posting.warmup_activity, "сеансов_было",
                        AsyncMock(return_value=1))

    await posting.publish_post(int(post_id))
    await posting.publish_post(int(post_id))
    async with SessionMaker() as session:
        post = await session.get(Post, int(post_id))
        notices = list(await session.scalars(select(Notification)))

    assert publisher.calls == []
    assert post.status is PostStatus.scheduled
    assert post.attempts == 0
    assert post.scheduled_time.replace(tzinfo=UTC) > datetime.now(UTC)
    assert "1 из 2" in post.error_message
    assert len([n for n in notices if n.title == "Публикация отложена до прогрева"]) == 1


async def test_warmup_deferral_preserves_account_queue_spacing(auth_client, monkeypatch):
    publisher = publisher_returning()
    project_id, account_id, first_id = await prepare(auth_client, monkeypatch, publisher)
    second_id = await schedule(auth_client, project_id, account_id, minutes=59)
    third_id = await schedule(auth_client, project_id, account_id, minutes=119)
    another_id = await make_account(auth_client, "another_queue")
    other_post_id = await schedule(auth_client, project_id, another_id, minutes=59)
    monkeypatch.setattr(settings, "warmup_sessions_before_post", 2)
    monkeypatch.setattr(posting.warmup_activity, "готов_публиковать", AsyncMock(return_value=False))
    monkeypatch.setattr(posting.warmup_activity, "сеансов_было", AsyncMock(return_value=0))

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.publish_via = PublishVia.vmos
        account.vmos_pad_code = "QUEUE-DEVICE"
        rows = [await session.get(Post, int(value)) for value in (first_id, second_id, third_id, other_post_id)]
        original = [row.scheduled_time for row in rows]
        await session.commit()

    await posting.publish_post(int(first_id))
    async with SessionMaker() as session:
        rows = [await session.get(Post, int(value)) for value in (first_id, second_id, third_id, other_post_id)]
        moved = [row.scheduled_time for row in rows]
        assert moved[0] > original[0]
        assert moved[1] - moved[0] == original[1] - original[0]
        assert moved[2] - moved[1] == original[2] - original[1]
        assert moved[3] == original[3]

    # A stale queued worker must not postpone the same future post again.
    await posting.publish_post(int(first_id))
    await posting.publish_post(int(second_id))
    async with SessionMaker() as session:
        rows = [await session.get(Post, int(value)) for value in (first_id, second_id, third_id, other_post_id)]
        assert [row.scheduled_time for row in rows] == moved


async def test_missing_phone_login_is_not_reported_as_only_missing_warmup(auth_client, monkeypatch):
    publisher = publisher_returning()
    _, account_id, post_id = await prepare(auth_client, monkeypatch, publisher)
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.publish_via = PublishVia.vmos
        account.vmos_pad_code = 'LOGIN-PREREQUISITE-PAD'
        await session.commit()
    monkeypatch.setattr(posting.warmup_activity, 'готов_публиковать', AsyncMock(return_value=False))
    await posting.publish_post(int(post_id))
    async with SessionMaker() as session:
        post = await session.get(Post, int(post_id))
        assert post.status is PostStatus.scheduled and post.attempts == 0
        assert post.error_message.startswith('Ожидается вход в аккаунт:')
        assert '0 из 2' not in post.error_message
    assert publisher.calls == []

async def test_mobile_timeout_retry_moves_later_posts_with_same_gap(auth_client, monkeypatch):
    from app.db.models import Platform

    project_id, account_id, first_id = await prepare(auth_client, monkeypatch, publisher_returning())
    next_id = await schedule(auth_client, project_id, account_id, minutes=59)
    monkeypatch.setitem(posting.ПУБЛИКАТОРЫ, (PublishVia.vmos, Platform.instagram),
                        publisher_failing(ErrorKind.timeout, "editor unavailable"))
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.publish_via = PublishVia.vmos
        account.vmos_pad_code = "TIMEOUT-DEVICE"
        from app.db.models import VmosTask
        session.add(VmosTask(id=-1255, account_id=account.id, pad_code=account.vmos_pad_code,
                            operation='login', status='success'))
        first = await session.get(Post, int(first_id))
        later = await session.get(Post, int(next_id))
        original_gap = later.scheduled_time - first.scheduled_time
        await session.commit()

    with pytest.raises(RuntimeError, match="editor unavailable"):
        await posting.publish_post(int(first_id))
    async with SessionMaker() as session:
        first = await session.get(Post, int(first_id))
        later = await session.get(Post, int(next_id))
        assert first.status is PostStatus.scheduled
        assert first.scheduled_time.replace(tzinfo=UTC) > datetime.now(UTC)
        assert later.scheduled_time - first.scheduled_time == original_gap
        assert first.error_message == "editor unavailable"


async def test_recovered_queue_preserves_irregular_gaps_after_late_delivery(auth_client, monkeypatch):
    project_id, account_id, first_id = await prepare(auth_client, monkeypatch, publisher_returning())
    second_id = await schedule(auth_client, project_id, account_id, minutes=59)
    third_id = await schedule(auth_client, project_id, account_id, minutes=119)
    now = datetime.now(UTC)
    first_gap = timedelta(minutes=47, seconds=21)
    second_gap = timedelta(hours=1, minutes=23, seconds=7)
    async with SessionMaker() as session:
        rows = [await session.get(Post, int(pid)) for pid in (first_id, second_id, third_id)]
        for offset, post in zip((timedelta(), first_gap, first_gap + second_gap), rows):
            post.scheduled_time = now - timedelta(minutes=20) + offset
            post.stats_json = {"queue_recovery": {"release": "test-recovery", "original_scheduled_time": post.scheduled_time.isoformat()}}
        rows[0].status = PostStatus.pending_review
        rows[0].actual_time = now
        assert await posting._align_recovered_queue_after_delivery(session, rows[0])
        assert rows[1].scheduled_time - rows[0].actual_time == first_gap
        assert rows[2].scheduled_time - rows[1].scheduled_time == second_gap
        assert not await posting._align_recovered_queue_after_delivery(session, rows[0])


async def test_delivery_gap_adjustment_leaves_non_recovery_posts_untouched():
    from types import SimpleNamespace
    assert not await posting._align_recovered_queue_after_delivery(object(), SimpleNamespace(stats_json=None, actual_time=datetime.now(UTC)))


async def test_inserted_retry_keeps_historical_time_and_future_gaps(auth_client, monkeypatch):
    project_id, account_id, first_id = await prepare(auth_client, monkeypatch, publisher_returning())
    second_id = await schedule(auth_client, project_id, account_id, minutes=59)
    third_id = await schedule(auth_client, project_id, account_id, minutes=119)
    now = datetime.now(UTC);gap = timedelta(hours=3, minutes=58, seconds=17)
    async with SessionMaker() as session:
        first, second, third = [await session.get(Post, int(pid)) for pid in (first_id, second_id, third_id)]
        historical = now-timedelta(days=1)
        first.stats_json = {"queue_recovery": {"release": "inserted-retry", "original_scheduled_time": historical.isoformat(), "spacing_anchor_time": now.isoformat()}}
        first.scheduled_time = now
        first.actual_time = now+timedelta(minutes=14)
        first.status = PostStatus.pending_review
        second.scheduled_time = now+gap
        third.scheduled_time = now+gap+timedelta(hours=4, seconds=19)
        second.stats_json = {"queue_recovery": {"release": "inserted-retry", "original_scheduled_time": (now+gap).isoformat()}}
        third.stats_json = {"queue_recovery": {"release": "inserted-retry", "original_scheduled_time": third.scheduled_time.isoformat()}}
        old_gap = third.scheduled_time-second.scheduled_time
        assert await posting._align_recovered_queue_after_delivery(session, first)
        assert second.scheduled_time-first.actual_time == gap
        assert third.scheduled_time-second.scheduled_time == old_gap
        assert first.stats_json["queue_recovery"]["original_scheduled_time"] == historical.isoformat()


@pytest.mark.parametrize('review_priority',[False,True])
async def test_any_busy_phone_operation_keeps_dates_without_spending_attempt(auth_client, monkeypatch,review_priority):
    from app.db.models import VmosTask
    publisher = publisher_returning()
    project_id, account_id, first_id = await prepare(auth_client, monkeypatch, publisher)
    second_id = await schedule(auth_client, project_id, account_id, minutes=59)
    monkeypatch.setattr(posting.warmup_activity, "готов_публиковать", AsyncMock(return_value=True))
    monkeypatch.setattr('app.services.vmos_submission_evidence.review_has_phone_priority',AsyncMock(return_value=review_priority))
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.publish_via = PublishVia.vmos
        account.vmos_pad_code = "SHARED-QUEUE-DEVICE"
        account.status = AccountStatus.active
        first = await session.get(Post, int(first_id))
        second = await session.get(Post, int(second_id))
        gap = second.scheduled_time - first.scheduled_time
        first_time=first.scheduled_time
        session.add(VmosTask(id=-1234, account_id=account.id, pad_code=account.vmos_pad_code,
                             operation="profile_direct", status="processing"))
        await session.commit()
    await posting.publish_post(int(first_id))
    await posting.publish_post(int(first_id))
    async with SessionMaker() as session:
        first = await session.get(Post, int(first_id))
        second = await session.get(Post, int(second_id))
        assert first.status is PostStatus.scheduled
        assert first.attempts == 0
        assert second.scheduled_time - first.scheduled_time == gap
        assert first.scheduled_time.replace(tzinfo=UTC) == first_time.replace(tzinfo=UTC)
    assert not publisher.calls


@pytest.mark.parametrize('blocker', ['SUBMISSION_INCOMPLETE','MUSIC_RIGHTS_CONFIRMATION_REQUIRED','PUBLIC_URL_UNAVAILABLE'])
async def test_incomplete_previous_submission_holds_only_its_account_without_moving_dates(auth_client, monkeypatch, blocker):
    from app.db.models import VmosTask
    publisher = publisher_returning()
    project_id, aid, first_id = await prepare(auth_client, monkeypatch, publisher)
    second_id = await schedule(auth_client, project_id, aid, minutes=59)
    third_id = await schedule(auth_client, project_id, aid, minutes=119)
    other_aid = await make_account(auth_client, 'unaffected_submission_queue')
    other_id = await schedule(auth_client, project_id, other_aid, minutes=61)
    monkeypatch.setattr(posting.warmup_activity, 'готов_публиковать', AsyncMock(return_value=True))
    async with SessionMaker() as s:
        account = await s.get(Account, UUID(aid))
        account.publish_via=PublishVia.vmos;account.vmos_pad_code='SUBMISSION-PAD';account.status=AccountStatus.active
        first,second,third,other=[await s.get(Post,int(i)) for i in (first_id,second_id,third_id,other_id)]
        now=datetime.now(UTC)
        first.status=PostStatus.pending_review;first.scheduled_time=now-timedelta(hours=1)
        second.scheduled_time=now-timedelta(seconds=10)
        third.scheduled_time=second.scheduled_time+timedelta(minutes=83,seconds=17)
        gap=third.scheduled_time-second.scheduled_time;other_time=other.scheduled_time;second_time=second.scheduled_time
        s.add(VmosTask(id=-555,account_id=account.id,post_id=first.id,pad_code=account.vmos_pad_code,
                      operation='publish_direct',status='uncertain',error_code=blocker))
        await s.commit()
    await posting.publish_post(int(second_id))
    enqueue = AsyncMock()
    monkeypatch.setattr(posting, 'enqueue', enqueue)
    await posting.scan_due_posts()
    await posting.scan_due_posts()
    enqueue.assert_not_awaited()
    async with SessionMaker() as s:
        second,third,other=[await s.get(Post,int(i)) for i in (second_id,third_id,other_id)]
        assert second.status is PostStatus.scheduled and second.attempts==0
        assert second.scheduled_time.replace(tzinfo=UTC)==second_time
        assert third.scheduled_time-second.scheduled_time==gap
        assert other.scheduled_time==other_time
        assert second.stats_json['queue_hold']['blocker_id']==int(first_id)
        assert third.stats_json['queue_hold']['blocker_id']==int(first_id)
        assert 'Очередь заблокирована' in second.error_message
        from app.schemas.posts import PostOut
        assert PostOut.of(second).confirmation_state=='queue_blocked'
    assert not publisher.calls


@pytest.mark.parametrize('session_state', ['missing','security_challenge','verified'])
async def test_mobile_login_gate_applies_even_when_warmup_is_ready(auth_client, monkeypatch, session_state):
    from app.db.models import Platform, VmosTask
    publisher=publisher_returning()
    project_id,aid,first_id=await prepare(auth_client,monkeypatch,publisher)
    second_id=await schedule(auth_client,project_id,aid,minutes=59)
    monkeypatch.setitem(posting.ПУБЛИКАТОРЫ,(PublishVia.vmos,Platform.instagram),publisher)
    monkeypatch.setattr(posting.warmup_activity,'готов_публиковать',AsyncMock(return_value=True))
    async with SessionMaker() as s:
        a=await s.get(Account,UUID(aid));a.publish_via=PublishVia.vmos;a.vmos_pad_code='LOGIN-GATE';a.status=AccountStatus.active
        first,second=[await s.get(Post,int(i)) for i in (first_id,second_id)]
        gap=second.scheduled_time-first.scheduled_time
        now=datetime.now(UTC)
        if session_state=='security_challenge':
            s.add(VmosTask(id=-1441,account_id=a.id,pad_code=a.vmos_pad_code,operation='login',status='success',created_at=now-timedelta(minutes=2)))
            s.add(VmosTask(id=-1442,account_id=a.id,pad_code=a.vmos_pad_code,operation='session_check',status='failed',error_code='SECURITY_CHALLENGE',created_at=now-timedelta(minutes=1)))
        elif session_state=='verified':
            s.add(VmosTask(id=-1441,account_id=a.id,pad_code=a.vmos_pad_code,operation='login',status='success'))
        await s.commit()
    await posting.publish_post(int(first_id))
    async with SessionMaker() as s:
        first,second=[await s.get(Post,int(i)) for i in (first_id,second_id)]
        a=await s.get(Account,UUID(aid));assert a.status is AccountStatus.active
        if session_state=='verified':
            assert len(publisher.calls)==1
        else:
            assert not publisher.calls and first.status is PostStatus.scheduled and first.attempts==0
            assert 'подтверждение входа' in first.error_message
            assert second.scheduled_time-first.scheduled_time==gap


@pytest.mark.parametrize(
    ("kind", "expected_status"),
    [
        (ErrorKind.auth, AccountStatus.paused),
        (ErrorKind.challenge, AccountStatus.paused),
    ],
)
async def test_account_goes_on_pause(auth_client, monkeypatch, kind, expected_status):
    """Капча и несостоявшийся вход снимают аккаунт с линии (ТЗ 3.3)."""
    _, account_id, post_id = await prepare(
        auth_client, monkeypatch, publisher_failing(kind, "нужна проверка")
    )

    with pytest.raises(tasks.TerminalTaskError):
        await posting.publish_post(int(post_id))

    async with SessionMaker() as session:
        post = await session.get(Post, int(post_id))
        account = await session.get(Account, UUID(account_id))
        notifications = list(await session.scalars(select(Notification)))

    assert account.status is expected_status
    assert post.status is PostStatus.failed
    assert post.error_message == "нужна проверка"
    assert any("паузе" in item.title for item in notifications)


async def test_rejected_file_does_not_touch_the_account(auth_client, monkeypatch):
    """Площадка не приняла файл — падает публикация, а не аккаунт.

    15.09.2026: `narezushki` сняли с линии из-за одного отклонённого ролика на
    85 секунд — при живой сессии и рабочем прокси. Днём раньше — из-за ролика
    на 244 секунды. Отказ в файле не говорит про аккаунт ничего, а пауза стоит
    дороже сбоя: встаёт вся очередь, и вернуть её может только человек.
    """
    _, account_id, post_id = await prepare(
        auth_client, monkeypatch, publisher_failing(ErrorKind.rejected, "не приняли ролик")
    )
    async with SessionMaker() as session:
        было = (await session.get(Account, UUID(account_id))).status

    with pytest.raises(tasks.TerminalTaskError):
        await posting.publish_post(int(post_id))

    async with SessionMaker() as session:
        post = await session.get(Post, int(post_id))
        account = await session.get(Account, UUID(account_id))
        notifications = list(await session.scalars(select(Notification)))

    assert account.status is было, "статус аккаунта тронули из-за отказа в файле"
    assert account.status is not AccountStatus.paused
    assert post.status is PostStatus.failed
    assert post.error_message == "не приняли ролик"
    assert not any("паузе" in item.title for item in notifications)
    assert any("не удалась" in item.title for item in notifications), (
        "о провале публикации всё равно надо сказать"
    )


async def test_ban_moves_queue_to_another_account(auth_client, monkeypatch):
    """Бан: статус, перенос очереди на живой аккаунт группы, уведомление."""
    project_id, banned_id, post_id = await prepare(
        auth_client, monkeypatch, publisher_failing(ErrorKind.banned, "аккаунт отключён")
    )
    spare_id = await make_account(auth_client, "history_spare")
    async with SessionMaker() as session:
        spare = await session.get(Account, UUID(spare_id))
        spare.status = AccountStatus.active
        await session.commit()
    future_post = await schedule(auth_client, project_id, banned_id, minutes=120)

    with pytest.raises(tasks.TerminalTaskError):
        await posting.publish_post(int(post_id))

    async with SessionMaker() as session:
        banned = await session.get(Account, UUID(banned_id))
        moved = await session.get(Post, int(future_post))
        notifications = list(await session.scalars(select(Notification)))

    assert banned.status is AccountStatus.banned
    assert str(moved.account_id) == spare_id
    assert any("перенесена" in item.title for item in notifications)


async def test_ban_without_replacement_warns(auth_client, monkeypatch):
    _, banned_id, post_id = await prepare(
        auth_client, monkeypatch, publisher_failing(ErrorKind.banned, "аккаунт отключён")
    )

    with pytest.raises(tasks.TerminalTaskError):
        await posting.publish_post(int(post_id))

    async with SessionMaker() as session:
        notifications = list(await session.scalars(select(Notification)))

    assert any("заменить некем" in item.body for item in notifications)


async def test_timeout_returns_post_to_schedule(auth_client, monkeypatch):
    """Пока попытки не исчерпаны, публикация ждёт следующего захода."""
    _, _, post_id = await prepare(
        auth_client, monkeypatch, publisher_failing(ErrorKind.timeout, "интерфейс завис")
    )

    with pytest.raises(RuntimeError) as info:
        await posting.publish_post(int(post_id))
    assert not isinstance(info.value, tasks.TerminalTaskError)

    async with SessionMaker() as session:
        post = await session.get(Post, int(post_id))

    assert post.status is PostStatus.scheduled
    assert post.attempts == 1


async def test_timeout_gives_up_after_three_attempts(auth_client, monkeypatch):
    _, account_id, post_id = await prepare(
        auth_client, monkeypatch, publisher_failing(ErrorKind.timeout, "интерфейс завис")
    )
    async with SessionMaker() as session:
        post = await session.get(Post, int(post_id))
        post.attempts = settings.publish_max_attempts - 1
        await session.commit()

    with pytest.raises(tasks.TerminalTaskError):
        await posting.publish_post(int(post_id))

    async with SessionMaker() as session:
        post = await session.get(Post, int(post_id))
        account = await session.get(Account, UUID(account_id))
        notifications = list(await session.scalars(select(Notification)))

    assert post.status is PostStatus.failed
    assert post.attempts == settings.publish_max_attempts
    # Таймаут не повод трогать аккаунт — виноват не он.
    assert account.status is AccountStatus.warming_up
    assert any("не удалась" in item.title for item in notifications)


async def test_banned_account_is_not_used(auth_client, monkeypatch):
    publisher = publisher_returning()
    _, account_id, post_id = await prepare(auth_client, monkeypatch, publisher)
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.status = AccountStatus.banned
        await session.commit()

    with pytest.raises(tasks.TerminalTaskError):
        await posting.publish_post(int(post_id))

    async with SessionMaker() as session:
        post = await session.get(Post, int(post_id))

    assert publisher.calls == []
    assert post.status is PostStatus.failed


async def test_missing_montage_is_reported(auth_client, monkeypatch):
    from app.db.models import Video

    publisher = publisher_returning()
    project_id, _, post_id = await prepare(auth_client, monkeypatch, publisher)
    async with SessionMaker() as session:
        video = await session.get(Video, int(project_id))
        video.processed_path = None
        await session.commit()

    with pytest.raises(tasks.TerminalTaskError):
        await posting.publish_post(int(post_id))

    async with SessionMaker() as session:
        post = await session.get(Post, int(post_id))

    assert publisher.calls == []
    assert "не найден" in post.error_message


async def test_account_platform_picks_the_publisher(auth_client, monkeypatch):
    """Публикация уходит в публикатор своей площадки, а не в чужой.

    Проверка не формальная: до появления таблицы `ПУБЛИКАТОРЫ` в
    `publish_post` был зашит один инстаграмный вызов, и аккаунт TikTok уехал
    бы со своими кредами в форму входа Instagram.
    """
    from app.db.models import Platform

    инстаграм = publisher_returning()
    тикток = publisher_returning("https://www.tiktok.com/@bot/video/7412345678901234567")
    _, account_id, post_id = await prepare(auth_client, monkeypatch, инстаграм)
    monkeypatch.setattr(posting, "publish_tiktok", тикток)
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.platform = Platform.tiktok
        await session.commit()

    await posting.publish_post(int(post_id))

    async with SessionMaker() as session:
        post = await session.get(Post, int(post_id))

    assert инстаграм.calls == [], "публикация ушла в чужую площадку"
    assert len(тикток.calls) == 1
    assert post.status is PostStatus.published
    assert post.post_url.startswith("https://www.tiktok.com/")


async def test_unknown_platform_is_stopped_before_the_browser(auth_client, monkeypatch):
    """Площадка без публикатора останавливает задачу с внятной причиной.

    Значение в перечислении может появиться раньше публикатора — так уже было
    с TikTok. Тогда задача обязана встать здесь, а не уехать в чужой браузер.
    """
    from app.db.models import Platform

    publisher = publisher_returning()
    _, account_id, post_id = await prepare(auth_client, monkeypatch, publisher)
    # Убираем TikTok из таблицы — так выглядит площадка, для которой
    # публикатора ещё не написали.
    monkeypatch.setitem(posting.ПУБЛИКАТОРЫ, (PublishVia.browser, Platform.tiktok), None)
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.platform = Platform.tiktok
        await session.commit()

    with pytest.raises(tasks.TerminalTaskError):
        await posting.publish_post(int(post_id))

    async with SessionMaker() as session:
        post = await session.get(Post, int(post_id))

    assert publisher.calls == []
    assert post.status is PostStatus.failed
    assert "ещё не готов" in post.error_message


async def test_scanner_enqueues_due_posts(auth_client, monkeypatch):
    publisher = publisher_returning()
    _, _, post_id = await prepare(auth_client, monkeypatch, publisher)

    await posting.scan_due_posts()
    await tasks.wait_idle(timeout=10)

    async with SessionMaker() as session:
        post = await session.get(Post, int(post_id))

    assert post.status is PostStatus.published


# ── Ротация ─────────────────────────────────────────────────────────────────


async def test_rotation_picks_least_loaded_account(auth_client, monkeypatch):
    publisher = publisher_returning()
    project_id, source_id, _ = await prepare(auth_client, monkeypatch, publisher)
    busy_id = await make_account(auth_client, "history_busy")
    free_id = await make_account(auth_client, "history_free")

    async with SessionMaker() as session:
        for account_id in (busy_id, free_id):
            account = await session.get(Account, UUID(account_id))
            account.status = AccountStatus.active
        await session.commit()

    await schedule(auth_client, project_id, busy_id, minutes=60)
    await schedule(auth_client, project_id, busy_id, minutes=90)

    async with SessionMaker() as session:
        source = await session.get(Account, UUID(source_id))
        replacement = await rotation.find_replacement(session, source)

    assert str(replacement.id) == free_id


async def test_rotation_ignores_other_groups(auth_client, monkeypatch):
    publisher = publisher_returning()
    _, source_id, _ = await prepare(auth_client, monkeypatch, publisher)
    other = await auth_client.post(
        "/accounts",
        json={
            "username": "facts_bot",
            "password": "pass",
            "groupTag": "Факты",
            "proxy": None,
            "totpSecret": None,
        },
    )
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(other.json()["id"]))
        account.status = AccountStatus.active
        source = await session.get(Account, UUID(source_id))
        await session.commit()
        replacement = await rotation.find_replacement(session, source)

    assert replacement is None


async def test_queue_lag_is_reported(auth_client, monkeypatch):
    """Отставание очереди не должно проходить молча: со стороны это выглядит
    как «не опубликовалось», хотя публикации просто идут по одной."""
    from sqlalchemy import select as sa_select

    from app.db.models import Log

    publisher = publisher_returning()
    project_id, account_id, _ = await prepare(auth_client, monkeypatch, publisher)
    # Публикация, срок которой прошёл давно.
    await schedule(auth_client, project_id, account_id, minutes=-90)

    await posting.scan_due_posts()
    await tasks.wait_idle(timeout=10)

    async with SessionMaker() as session:
        warnings = list(
            await session.scalars(sa_select(Log).where(Log.level == "WARNING"))
        )

    assert any("отстаёт" in item.message for item in warnings)
