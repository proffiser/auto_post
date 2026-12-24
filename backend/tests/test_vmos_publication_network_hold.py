from unittest.mock import AsyncMock
from datetime import datetime, UTC, timedelta

import pytest

from app.db.base import SessionMaker
from app.db.models import Account, AccountStatus, Post, PostStatus, VmosTask, PublishVia
from app.services import vmos_publication_review as review
from tests.test_vmos_publication_review import pending


@pytest.mark.parametrize('allow_phone', [False, True])
@pytest.mark.parametrize('has_task', [False, True])
async def test_network_hold_survives_forced_status_refresh_without_phone_or_retry(
        auth_client, monkeypatch, allow_phone, has_task):
    pid, aid, *_ = await pending(auth_client, monkeypatch)
    reader = AsyncMock()
    monkeypatch.setattr(review, '_read_link', reader)
    async with SessionMaker() as session:
        account = await session.get(Account, aid)
        account.classification_json = {'network_hold': {'reason': 'DEVICE_PROXY_UNAVAILABLE'}}
        post = await session.get(Post, pid)
        post.stats_json = {'publication_confirmation': {'phone_attempts': 2}}
        unchanged = (post.scheduled_time, post.actual_time, post.attempts)
        if not has_task:
            await session.delete(await session.get(VmosTask, 123))
        await session.commit()
    for _ in range(2):
        assert not await review.review_post(pid, allow_phone=allow_phone, respect_due=False)
    reader.assert_not_awaited()
    async with SessionMaker() as session:
        post = await session.get(Post, pid)
        assert post.status is PostStatus.pending_review and post.post_url is None
        assert (post.scheduled_time, post.actual_time, post.attempts) == unchanged
        state = post.stats_json['publication_confirmation']
        assert state['state'] == 'manual_review' and state['next_check_at'] is None
        assert state['error_code'] == 'DEVICE_PROXY_UNAVAILABLE' and state['phone_attempts'] == 2
        assert 'Прокси телефона недоступен' in post.error_message


async def test_clearing_confirmed_network_hold_allows_normal_confirmation_again(auth_client, monkeypatch):
    pid, aid, *_ = await pending(auth_client, monkeypatch)
    async with SessionMaker() as session:
        account = await session.get(Account, aid)
        account.classification_json = {'network_hold': {'reason': 'DEVICE_PROXY_UNAVAILABLE'}}
        await session.commit()
    await review.review_post(pid, respect_due=False)
    async with SessionMaker() as session:
        account = await session.get(Account, aid)
        account.classification_json = {}
        await session.commit()
    await review.review_post(pid, respect_due=False)
    async with SessionMaker() as session:
        post = await session.get(Post, pid)
        assert post.status is PostStatus.pending_review
        assert post.stats_json['publication_confirmation']['state'] == 'waiting_phone'


async def test_already_queued_publish_waits_without_failing_paused_network_account(auth_client, monkeypatch):
    from app.services import posting
    pid, aid, *_ = await pending(auth_client, monkeypatch)
    publisher = AsyncMock()
    monkeypatch.setattr(posting, 'publish_vmos', publisher)
    async with SessionMaker() as session:
        account = await session.get(Account, aid)
        account.status = AccountStatus.paused
        account.classification_json = {'network_hold': {'reason': 'DEVICE_PROXY_UNAVAILABLE'}}
        post = await session.get(Post, pid)
        post.status = PostStatus.scheduled
        post.actual_time = None
        post.scheduled_time = datetime.now(UTC) - timedelta(minutes=5)
        before = review._utc(post.scheduled_time), post.attempts
        await session.commit()
    await posting.publish_post(pid)
    publisher.assert_not_awaited()
    async with SessionMaker() as session:
        post = await session.get(Post, pid)
        assert post.status is PostStatus.scheduled
        assert (review._utc(post.scheduled_time), post.attempts) == before
        assert 'Расписание сохранено' in post.error_message


async def test_held_queue_does_not_consume_scanner_batch_or_block_healthy_phone(auth_client, monkeypatch):
    from app.services import posting
    from app.core.config import settings
    pid, aid, *_ = await pending(auth_client, monkeypatch)
    monkeypatch.setattr(settings, 'posting_enabled', True)
    enqueue = AsyncMock()
    monkeypatch.setattr(posting, 'enqueue', enqueue)
    monkeypatch.setattr(posting.warmup, 'finish_ready_accounts', AsyncMock())
    monkeypatch.setattr(posting.warmup, 'allowed_now', AsyncMock(return_value=True))
    async with SessionMaker() as session:
        account = await session.get(Account, aid)
        account.status = AccountStatus.paused
        account.classification_json = {'network_hold': {'reason': 'DEVICE_PROXY_UNAVAILABLE'}}
        post = await session.get(Post, pid)
        post.status = PostStatus.scheduled
        post.scheduled_time = datetime.now(UTC) - timedelta(hours=2)
        for _ in range(50):
            session.add(Post(account_id=aid, video_id=post.video_id, status=PostStatus.scheduled,
                             scheduled_time=post.scheduled_time))
        healthy = Account(user_id=account.user_id, login='healthy-phone', platform=account.platform,
                          password_encrypted=account.password_encrypted, status=AccountStatus.active,
                          publish_via=PublishVia.vmos, vmos_pad_code='OTHER-PHONE')
        session.add(healthy)
        await session.flush()
        ready = Post(account_id=healthy.id, video_id=post.video_id, status=PostStatus.scheduled,
                     scheduled_time=datetime.now(UTC) - timedelta(minutes=5))
        session.add(ready)
        await session.commit()
        ready_id = ready.id
    await posting.scan_due_posts()
    enqueue.assert_awaited_once_with('posting', post_id=ready_id)
