import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import Account, AccountStatus, Platform, PublishVia, VmosTask,Post,PostStatus
from app.services import stats, tasks
from tests.test_stats import activate, make_published
from tests.test_posts import make_account


@pytest.fixture(autouse=True)
def explicit_phone_fallback(monkeypatch):
    monkeypatch.setattr(settings, "stats_phone_fallback_enabled", True)


async def accounts_with_shared_phone(client):
    ids = [UUID(await make_account(client, name)) for name in ("queue_tt", "queue_ig")]
    now = datetime.now(UTC)
    for index, aid in enumerate(ids):
        await activate(str(aid)); await make_published(client, str(aid), count=1)
        async with SessionMaker() as s:
            a = await s.get(Account, aid)
            a.platform = Platform.tiktok if index == 0 else Platform.instagram
            a.publish_via = PublishVia.vmos; a.vmos_pad_code = "SHARED"
            a.vmos_manual_login_verified_at = now
            s.add(VmosTask(id=-100-index, account_id=aid, pad_code="SHARED", operation="live_control",
                           status="success", phase="metrics_completed", created_at=now-timedelta(hours=2-index)))
            await s.commit()
    return ids


async def test_slow_tiktok_web_read_cannot_be_overtaken_by_instagram(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "monitoring_enabled", True)
    tt, ig = await accounts_with_shared_phone(auth_client)
    entered = asyncio.Event(); release = asyncio.Event(); calls = []
    async def collect(account_id,*,phone_only=False):
        assert phone_only
        calls.append(account_id); entered.set()
        await release.wait()
        async with SessionMaker() as s:
            s.add(VmosTask(id=-200-len(calls), account_id=UUID(account_id), pad_code="SHARED",
                           operation="live_control", status="success", phase="metrics_completed"))
            await s.commit()
            posts=list(await s.scalars(select(Post).where(Post.account_id==UUID(account_id))))
        for post in posts:await stats.persist_observation(account_id,post.id,{'views':10},'phone',lane='phone')
    monkeypatch.setattr(stats, "collect_account_stats", collect)
    try:
        await stats.collect_mobile_stats(); await asyncio.wait_for(entered.wait(), 5)
        await stats.collect_mobile_stats(); await asyncio.sleep(.05)
        assert calls == [str(tt)]
    finally:
        release.set(); await tasks.wait_idle(timeout=10)
    await stats.collect_mobile_stats(); await tasks.wait_idle(timeout=10)
    assert calls == [str(tt), str(ig)]


async def test_general_collection_does_not_bypass_phone_dispatcher(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "monitoring_enabled", True)
    await accounts_with_shared_phone(auth_client)
    enqueue = AsyncMock(return_value=True); monkeypatch.setattr(stats, "enqueue", enqueue)
    await stats.collect_all_stats()
    enqueue.assert_any_await("mobile_stats_collection", pad_code="SHARED")
    assert all(c.args[0] in {'stats_public_collection','mobile_stats_collection'} for c in enqueue.await_args_list)


async def test_account_without_session_does_not_block_other_phone_accounts(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "monitoring_enabled", True)
    tt, ig = await accounts_with_shared_phone(auth_client)
    async with SessionMaker() as s:
        a = await s.get(Account, tt); a.vmos_manual_login_verified_at = None; await s.commit()
    collect = AsyncMock(); monkeypatch.setattr(stats, "collect_account_stats", collect)
    await stats.collect_mobile_device_stats("SHARED")
    collect.assert_awaited_once_with(str(ig),phone_only=True)


async def test_publishing_phone_always_has_priority(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "monitoring_enabled", True)
    tt, ig = await accounts_with_shared_phone(auth_client)
    async with SessionMaker() as s:
        s.add(VmosTask(id=-300, account_id=tt, pad_code="SHARED", operation="publish_direct", status="processing"))
        await s.commit()
    collect = AsyncMock(); monkeypatch.setattr(stats, "collect_account_stats", collect)
    await stats.collect_mobile_device_stats("SHARED")
    collect.assert_not_awaited()


@pytest.mark.parametrize('post_status,blocks',[(PostStatus.scheduled,False),(PostStatus.publishing,True)])
async def test_paused_account_schedule_does_not_reserve_another_accounts_phone(auth_client,monkeypatch,post_status,blocks):
    from app.services import vmos_tiktok_stats,vmos_publication_review
    monkeypatch.setattr(settings,'monitoring_enabled',True)
    tt,ig=await accounts_with_shared_phone(auth_client)
    async with SessionMaker() as s:
        a=await s.get(Account,tt);a.status=AccountStatus.paused
        published=await s.scalar(select(Post).where(Post.account_id==tt))
        s.add(Post(account_id=tt,video_id=published.video_id,status=post_status,scheduled_time=datetime.now(UTC)-timedelta(minutes=1)))
        await s.commit()
        assert await vmos_tiktok_stats._imminent(s,'SHARED',1) is blocks
        assert await vmos_publication_review._imminent_publication(s,'SHARED',datetime.now(UTC)) is blocks
    collect=AsyncMock();monkeypatch.setattr(stats,'collect_account_stats',collect)
    await stats.collect_mobile_device_stats('SHARED')
    if blocks:collect.assert_not_awaited()
    else:collect.assert_awaited_once_with(str(ig),phone_only=True)
