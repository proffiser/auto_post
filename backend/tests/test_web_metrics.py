import asyncio
from datetime import UTC, datetime
from uuid import UUID
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import Account, Platform, Post, PublishVia, VmosTask
from app.services import stats, web_metrics
from tests.test_posts import make_account
from tests.test_stats import activate, make_published


@pytest.fixture(autouse=True)
def web_mode(monkeypatch):
    monkeypatch.setattr(settings, 'stats_phone_fallback_enabled', False)
    monkeypatch.setattr(settings, 'monitoring_enabled', True)


def test_counters_are_bound_to_exact_tiktok_video_and_author():
    item={'id':'7700000000000000001','author':{'uniqueId':'owner'},'stats':{'playCount':32,'diggCount':'0','commentCount':None,'shareCount':-1}}
    assert web_metrics.payload_metrics({'itemInfo':{'itemStruct':item}},item['id'],'tiktok','OWNER')=={'views':32,'likes':0}
    assert web_metrics.payload_metrics(item,'7700000000000000002','tiktok','owner')=={}
    assert web_metrics.payload_metrics(item,item['id'],'tiktok','someone_else')=={}
    assert web_metrics.counter(True) is None


def test_instagram_response_ignores_recommendations_and_hidden_metrics():
    payload={'items':[{'code':'Chosen','user':{'username':'owner'},'play_count':172,'like_count':4,'comment_count':0},
                      {'code':'Other','play_count':900000}, {'code':'Chosen','user':{'username':'foreign'},'play_count':200}]}
    assert web_metrics.payload_metrics(payload,'Chosen','instagram','owner')=={'views':172,'likes':4,'comments':0}
    assert web_metrics.instagram_meta_metrics('4 likes, 0 comments - owner on November 21, 2026: hi',
                'https://www.instagram.com/reel/Chosen/','Chosen','owner')=={'likes':4,'comments':0}
    assert web_metrics.instagram_meta_metrics('4 likes, 0 comments - owner November 21, 2026: hi',
                'https://www.instagram.com/owner/reel/Chosen/','Chosen','owner')=={'likes':4,'comments':0}
    assert web_metrics.instagram_meta_metrics('4 likes, 0 comments - owner on November 21, 2026: hi',
                'https://www.instagram.com/reel/Other/','Chosen','owner')=={}
    assert web_metrics.instagram_meta_metrics('4 likes, 0 comments - foreign on today',
                'https://www.instagram.com/reel/Chosen/','Chosen','owner')=={}
    assert web_metrics.media_key('https://instagram.com.evil/reel/Chosen/','instagram') is None


async def fixture_account(client,platform=Platform.tiktok):
    aid=await make_account(client,'web_owner');await activate(aid)
    await make_published(client,aid,count=1)
    async with SessionMaker() as s:
        a=await s.get(Account,UUID(aid));a.platform=platform;a.publish_via=PublishVia.vmos;a.vmos_pad_code='BUSY_PHONE'
        p=await s.scalar(select(Post).where(Post.account_id==a.id))
        p.post_url='https://www.tiktok.com/@web_owner/video/7700000000000000001' if platform is Platform.tiktok else 'https://www.instagram.com/reel/Chosen/'
        p.stats_json={'views':150,'publication_confirmation':{'state':'verified_phone'}}
        s.add(VmosTask(id=-801,account_id=a.id,pad_code='BUSY_PHONE',operation='publish_direct',status='processing'))
        await s.commit()
        return aid,p.id,p.scheduled_time


async def test_web_observations_work_while_phone_publishes_and_never_take_it(auth_client,monkeypatch):
    aid,pid,scheduled=await fixture_account(auth_client)
    monkeypatch.setattr(stats.tiktok_publisher,'public_video_stats',lambda *_:{'views':172,'likes':4,'comments':0,'shares':0})
    phone=AsyncMock(side_effect=AssertionError('must never open phone'))
    browser=AsyncMock(side_effect=AssertionError('HTTP result is already complete'))
    monkeypatch.setattr(stats,'collect_phone_metrics',phone);monkeypatch.setattr(web_metrics,'collect',browser)
    await stats.collect_account_stats(aid)
    async with SessionMaker() as s:
        p=await s.get(Post,pid)
        assert p.stats_json['views']==172 and p.stats_json['likes']==4
        assert p.stats_json['publication_confirmation']['state']=='verified_phone'
        assert p.status.value=='published' and p.scheduled_time==scheduled
        assert (await s.get(VmosTask,-801)).status=='processing'
    phone.assert_not_awaited();browser.assert_not_awaited()


async def test_rendered_web_partial_observation_preserves_unknown_views(auth_client,monkeypatch):
    aid,pid,_=await fixture_account(auth_client,Platform.instagram)
    async def browser(account,platform,urls,*,on_observation):
        assert account.password=='' and platform=='instagram' and pid in urls
        await on_observation(pid,{'likes':4,'comments':0})
        return {pid:{'likes':4,'comments':0}}
    monkeypatch.setattr(web_metrics,'collect',browser)
    phone=AsyncMock();monkeypatch.setattr(stats,'collect_instagram_phone_metrics',phone)
    await stats.collect_account_stats(aid)
    async with SessionMaker() as s:
        p=await s.get(Post,pid)
        assert p.stats_json['views']==150 and p.stats_json['likes']==4 and p.stats_json['comments']==0
        assert p.stats_json['metric_sources']['likes']=='web_browser'
        assert 'views' not in p.stats_json['metric_collected_at']
    phone.assert_not_awaited()


async def test_web_failure_backs_off_without_zeroing_or_phone_fallback(auth_client,monkeypatch):
    aid,pid,_=await fixture_account(auth_client)
    monkeypatch.setattr(stats.tiktok_publisher,'public_video_stats',lambda *_:None)
    browser=AsyncMock(side_effect=RuntimeError('unavailable'))
    phone=AsyncMock(side_effect=AssertionError('no fallback'))
    monkeypatch.setattr(web_metrics,'collect',browser);monkeypatch.setattr(stats,'collect_phone_metrics',phone)
    await stats.collect_account_stats(aid,due_only=True)
    await stats.collect_account_stats(aid,due_only=True)
    async with SessionMaker() as s:
        p=await s.get(Post,pid)
        assert p.stats_json['views']==150 and not p.stats_json.get('collected_at')
        assert stats.refresh.lane_state(p,'general')['status']=='UNAVAILABLE'
        assert (await s.get(Account,UUID(aid))).status.value=='active'
    browser.assert_awaited_once();phone.assert_not_awaited()


async def test_disabled_mobile_dispatch_and_direct_phone_jobs_do_nothing(auth_client,monkeypatch):
    aid,pid,_=await fixture_account(auth_client)
    enqueue=AsyncMock();phone=AsyncMock()
    monkeypatch.setattr(stats,'enqueue',enqueue);monkeypatch.setattr(stats,'collect_phone_metrics',phone)
    await stats.collect_all_stats()
    enqueue.assert_awaited_once_with('stats_collection',account_id=aid,due_only=True)
    await stats.collect_mobile_device_stats('BUSY_PHONE')
    await stats.collect_account_stats(aid,phone_only=True)
    phone.assert_not_awaited()


async def test_competing_refresh_does_not_finish_another_running_web_attempt(auth_client,monkeypatch):
    aid,pid,_=await fixture_account(auth_client,Platform.instagram)
    entered=asyncio.Event();release=asyncio.Event()
    async def browser(*args,**kwargs):
        entered.set();await release.wait();return {}
    monkeypatch.setattr(web_metrics,'collect',browser)
    first=asyncio.create_task(stats.collect_account_stats(aid))
    try:
        await asyncio.wait_for(entered.wait(),5)
        await stats.collect_account_stats(aid)
        async with SessionMaker() as s:
            p=await s.get(Post,pid)
            assert stats.refresh.lane_state(p,'general')['status']=='COLLECTING'
    finally:
        release.set();await first
