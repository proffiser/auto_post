from datetime import UTC, datetime, timedelta
from uuid import UUID
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import Account, AccountStatus, Post, PostStatus, PublishVia, VmosTask, WarmupAction, WarmupKind
from app.services import vmos_tasks
from tests.test_posts import make_ready_project


@pytest.fixture
async def queued(auth_client):
    project = await make_ready_project(auth_client)
    response = await auth_client.post('/accounts', json={
        'platform': 'tiktok', 'username': 'warmup_priority', 'password': 'synthetic',
        'vmosPadCode': 'PRIORITY-PAD', 'publishVia': 'browser',
    })
    assert response.status_code == 201
    aid = UUID(response.json()['id'])
    response = await auth_client.post('/posts/schedule', json={
        'projectId': project, 'accountId': str(aid),
        'scheduledTime': (datetime.now(UTC) + timedelta(minutes=2)).isoformat(),
    })
    assert response.status_code == 201
    async with SessionMaker() as s:
        a = await s.get(Account, aid)
        a.publish_via = PublishVia.vmos
        a.status = AccountStatus.active
        s.add(VmosTask(id=-901, account_id=aid, pad_code='PRIORITY-PAD',
                       operation='login', status='success'))
        await s.commit()
    return aid, int(response.json()['id'])


@pytest.mark.parametrize('blocker', ['warmup', 'login', 'incomplete', 'music', 'link', 'paused', 'none', 'publishing'])
async def test_only_runnable_sends_take_warmup_priority(queued, monkeypatch, blocker):
    aid, pid = queued
    monkeypatch.setattr(settings, 'warmup_sessions_before_post', 2 if blocker == 'warmup' else 0)
    async with SessionMaker() as s:
        a = await s.get(Account, aid)
        p = await s.get(Post, pid)
        if blocker == 'login':
            t = await s.get(VmosTask, -901)
            t.status = 'failed'
        elif blocker == 'paused':
            a.status = AccountStatus.paused
        elif blocker == 'publishing':
            p.status = PostStatus.publishing
        elif blocker in ('incomplete','music','link'):
            earlier = Post(account_id=aid, video_id=p.video_id, platform=p.platform,
                           status=PostStatus.pending_review, scheduled_time=p.scheduled_time-timedelta(hours=1))
            s.add(earlier)
            await s.flush()
            s.add(VmosTask(id=-902, account_id=aid, post_id=earlier.id,
                           pad_code='PRIORITY-PAD', operation='publish_direct',
                           status='uncertain', error_code={'music':'MUSIC_RIGHTS_CONFIRMATION_REQUIRED','link':'PUBLIC_URL_UNAVAILABLE'}.get(blocker,'SUBMISSION_INCOMPLETE')))
        await s.commit()
        assert await vmos_tasks.publication_has_phone_priority(
            s, 'PRIORITY-PAD', datetime.now(UTC)+timedelta(minutes=5)) == (blocker in ('none', 'publishing'))
        assert not await vmos_tasks.publication_has_phone_priority(
            s, 'OTHER-PAD', datetime.now(UTC)+timedelta(minutes=5))


async def test_two_real_warmup_sessions_allow_publication_priority(queued, monkeypatch):
    aid, _ = queued
    monkeypatch.setattr(settings, 'warmup_sessions_before_post', 2)
    async with SessionMaker() as s:
        for i in range(2):
            s.add(WarmupAction(account_id=aid, kind=WarmupKind.session,
                               target=f'vmos:synthetic-{i}', seconds=650))
        await s.commit()
        assert await vmos_tasks.publication_has_phone_priority(
            s, 'PRIORITY-PAD', datetime.now(UTC)+timedelta(minutes=5))


async def test_started_warmup_does_not_interrupt_itself_for_its_gated_post(queued, monkeypatch):
    aid, _ = queued
    monkeypatch.setattr(settings, 'warmup_sessions_before_post', 2)
    from contextlib import asynccontextmanager
    @asynccontextmanager
    async def client():
        yield object()
    class Phone:
        def __init__(self, *_args, **_kw):
            pass
        async def warmup(self, **kw):
            assert await kw['stop_if']() is False
            return 650, 5, 0
    monkeypatch.setattr(vmos_tasks.vmos_tiktok, 'client', client)
    monkeypatch.setattr(vmos_tasks, 'TikTokPhone', Phone)
    async with SessionMaker() as s:
        s.add(VmosTask(id=-903, account_id=aid, pad_code='PRIORITY-PAD',
                       operation='warmup_direct', status='processing'))
        await s.commit()
    await vmos_tasks.run_direct_warmup(-903, duration_seconds=650)
    async with SessionMaker() as s:
        assert (await s.get(VmosTask, -903)).status == 'success'
        actions = list(await s.scalars(select(WarmupAction).where(WarmupAction.account_id == aid)))
        assert len(actions) == 1 and actions[0].seconds == 650


async def test_scheduler_starts_required_warmup_despite_its_waiting_post(queued, monkeypatch):
    monkeypatch.setattr(settings, 'warmup_sessions_before_post', 2)
    monkeypatch.setattr(settings, 'vmos_warmup_enabled', True)
    monkeypatch.setattr(vmos_tasks.warmup_activity, 'тихий_час', lambda *_: False)
    monkeypatch.setattr(vmos_tasks.warmup_activity, 'цель_сеансов', lambda *_: 4)
    monkeypatch.setattr(vmos_tasks.random, 'random', lambda: 0.1)
    run = AsyncMock()
    monkeypatch.setattr(vmos_tasks, 'run_direct_warmup', run)
    await vmos_tasks.schedule_warmup()
    run.assert_awaited_once()
