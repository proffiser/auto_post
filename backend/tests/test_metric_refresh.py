"""Timing, durable refresh intent and incremental collection without live sites."""
import asyncio,threading,time
from datetime import UTC,datetime,timedelta
from types import SimpleNamespace
from uuid import UUID
from unittest.mock import AsyncMock
import pytest
from sqlalchemy import select,func
from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import Account,Platform,PublishVia,Post,PostMetricSnapshot,VmosTask,PostStatus
from app.services import stats,metric_refresh as refresh
from tests.test_posts import make_account
from tests.test_stats import make_published,activate


def post(age=60,values=None):
    now=datetime.now(UTC)
    return SimpleNamespace(actual_time=now-timedelta(seconds=age),scheduled_time=now-timedelta(seconds=age),
        stats_json=values or {},post_url='https://www.tiktok.com/@test/video/7700000000000000001')


def test_new_publication_first_read_and_manual_override():
    p=post(age=60)
    assert not refresh.due(p,'public')
    p.stats_json={'metrics_collection':{'requested_at':datetime.now(UTC).isoformat()}}
    assert refresh.due(p,'public')
    assert refresh.cadence(post(age=3600))<refresh.cadence(post(age=20*3600))<refresh.cadence(post(age=48*3600))


def test_view_only_observation_does_not_refresh_likes_or_invent_zero():
    old=(datetime.now(UTC)-timedelta(hours=3)).isoformat()
    values=refresh.merge({'views':80,'likes':4,'metric_collected_at':{'likes':old},'publication_confirmation':{'state':'verified'}},{'views':0,'likes':None})
    assert values['views']==0 and values['likes']==4
    assert values['metric_collected_at']['likes']==old
    assert values['metric_collected_at']['views']!=old
    assert values['publication_confirmation']['state']=='verified'
    assert refresh.clean_values({'views':float('nan'),'likes':True,'comments':-1,'shares':'2'})=={}


def test_backoff_keeps_old_observation_and_phone_can_fill_missing_likes():
    p=post(age=3600)
    refresh.set_lane(p,'public','COLLECTING')
    refresh.set_lane(p,'public','UNAVAILABLE',reason='Unavailable')
    assert not refresh.due(p,'public') and refresh.phone_due(p,'tiktok')
    p.stats_json=refresh.merge(p.stats_json,{'views':12})
    assert refresh.phone_due(p,'tiktok')
    p.stats_json=refresh.merge(p.stats_json,{'likes':0,'comments':0,'shares':0})
    assert not refresh.phone_due(p,'tiktok')


async def fixture_posts(client,count=2):
    aid=await make_account(client,'metric_fixture');await activate(aid)
    await make_published(client,aid,count=count)
    async with SessionMaker() as s:
        account=await s.get(Account,UUID(aid));account.platform=Platform.tiktok
        account.publish_via=PublishVia.vmos;account.vmos_pad_code='METRICS_TEST'
        rows=list(await s.scalars(select(Post).where(Post.account_id==UUID(aid)).order_by(Post.id)))
        for i,p in enumerate(rows):
            p.platform=Platform.tiktok;p.post_url=f'https://www.tiktok.com/@metric_fixture/video/{7700000000000000001+i}'
        await s.commit()
        return aid,rows


async def test_fast_result_is_visible_before_other_public_request_finishes(auth_client,monkeypatch):
    aid,rows=await fixture_posts(auth_client)
    entered=threading.Event();release=threading.Event()
    slow=rows[1].post_url.split('/')[-1]
    def collect(number,login):
        if number==slow:
            entered.set();assert release.wait(8)
        return {'views':33,'likes':2,'comments':0,'shares':0}
    monkeypatch.setattr(stats.tiktok_publisher,'public_video_stats',collect)
    run=asyncio.create_task(stats.collect_public_posts(aid,'metric_fixture',rows))
    try:
        for _ in range(100):
            async with SessionMaker() as s:
                first=await s.get(Post,rows[0].id)
                if first.stats_json.get('collected_at'):break
            await asyncio.sleep(.02)
        assert first.stats_json.get('views')==33
        assert entered.is_set() and not run.done()
    finally:
        release.set();await run
    async with SessionMaker() as s:
        assert await s.scalar(select(func.count()).select_from(PostMetricSnapshot))==2


async def test_failed_public_source_is_bounded_and_does_not_zero_values(auth_client,monkeypatch):
    aid,rows=await fixture_posts(auth_client,count=8)
    calls=[]
    def unavailable(number,login):calls.append(number);return None
    monkeypatch.setattr(stats.tiktok_publisher,'public_video_stats',unavailable)
    await stats.collect_public_posts(aid,'metric_fixture',rows)
    assert len(calls)==3
    async with SessionMaker() as s:
        records=list(await s.scalars(select(Post)))
        assert all(not p.stats_json.get('collected_at') for p in records)
        assert all(not refresh.due(p,'public') for p in records)
    await stats.collect_public_posts(aid,'metric_fixture',records)
    assert len(calls)==3


async def test_public_requests_have_bounded_parallelism(auth_client,monkeypatch):
    aid,rows=await fixture_posts(auth_client,count=7)
    lock=threading.Lock();active=0;maximum=0;overlap=threading.Event()
    def collect(number,login):
        nonlocal active,maximum
        with lock:
            active+=1;maximum=max(maximum,active)
            if active>=2:overlap.set()
        # Observe actual overlap instead of depending on thread startup within
        # a 30 ms sleep on a loaded Windows runner.
        assert overlap.wait(5)
        with lock:active-=1
        return {'views':10,'likes':0,'comments':0,'shares':0}
    monkeypatch.setattr(stats.tiktok_publisher,'public_video_stats',collect)
    result=await stats.collect_public_posts(aid,'metric_fixture',rows)
    assert len(result)==7 and 1<maximum<=settings.stats_public_concurrency


async def test_phone_observation_is_saved_before_phone_round_returns(auth_client,monkeypatch):
    aid,rows=await fixture_posts(auth_client)
    observed=asyncio.Event();release=asyncio.Event()
    async def phone(account_id,urls,*,on_observation):
        await on_observation(rows[0].id,{'views':91})
        observed.set();await release.wait()
        return {rows[0].id:{'views':91},rows[1].id:{'views':72}}
    monkeypatch.setattr(stats,'collect_phone_metrics',phone)
    task=asyncio.create_task(stats.collect_phone_posts(aid,rows,Platform.tiktok))
    try:
        await asyncio.wait_for(observed.wait(),5)
        async with SessionMaker() as s:
            assert (await s.get(Post,rows[0].id)).stats_json['views']==91
        assert not task.done()
    finally:release.set();await task
    async with SessionMaker() as s:
        assert await s.scalar(select(func.count()).select_from(PostMetricSnapshot))==2


async def test_manual_refresh_is_durable_throttled_and_does_not_fake_observation(auth_client,monkeypatch):
    monkeypatch.setattr(settings,'monitoring_enabled',True);monkeypatch.setattr(settings,'role','api')
    aid,rows=await fixture_posts(auth_client,count=1)
    payload={'post_ids':[rows[0].id]}
    first=await auth_client.post('/posts/metrics/refresh',json=payload)
    assert first.status_code==202 and first.json()['requested']==1,first.text
    second=await auth_client.post('/posts/metrics/refresh',json=payload)
    assert second.json()['requested']==0
    async with SessionMaker() as s:
        stored=await s.get(Post,rows[0].id)
        assert refresh.requested(stored,'public') and not stored.stats_json.get('collected_at')
    response=(await auth_client.get('/posts?status=published')).json()['items'][0]
    assert response['metricsStatus']=='QUEUED'
    hidden=await auth_client.post('/posts/metrics/refresh',json={'post_ids':[rows[0].id,999999]})
    assert hidden.status_code==404


async def test_api_exposes_independent_field_times_and_unknown_metrics(auth_client):
    aid,rows=await fixture_posts(auth_client,count=1)
    await stats.persist_observation(aid,rows[0].id,{'views':0},'phone',lane='phone')
    response=(await auth_client.get('/posts?status=published')).json()['items'][0]
    assert response['statsAvailableMetrics']==['views']
    assert set(response['statsMetricCollectedAt'])=={'views'}
    assert response['stats']['views']==0


async def test_concurrent_sources_keep_both_metrics_and_confirmation(auth_client):
    aid,rows=await fixture_posts(auth_client,count=1)
    async with SessionMaker() as s:
        p=await s.get(Post,rows[0].id);p.stats_json={'publication_confirmation':{'state':'verified'}};await s.commit()
    await asyncio.gather(stats.persist_observation(aid,rows[0].id,{'views':100},'phone',lane='phone'),
        stats.persist_observation(aid,rows[0].id,{'likes':8},'public_page',lane='public'))
    async with SessionMaker() as s:
        values=(await s.get(Post,rows[0].id)).stats_json
        assert values['views']==100 and values['likes']==8
        assert values['publication_confirmation']['state']=='verified'


async def test_busy_phone_does_not_block_public_dispatch(auth_client,monkeypatch):
    monkeypatch.setattr(settings,'monitoring_enabled',True)
    aid,rows=await fixture_posts(auth_client,count=1)
    async with SessionMaker() as s:
        s.add(VmosTask(id=-456,account_id=UUID(aid),pad_code='METRICS_TEST',operation='publish_direct',status='processing'))
        await s.commit()
    enqueue=AsyncMock();monkeypatch.setattr(stats,'enqueue',enqueue)
    await stats.collect_all_stats()
    enqueue.assert_any_await('stats_collection',account_id=aid,due_only=True)


async def test_imminent_publication_defers_phone_and_exposes_reason(auth_client,monkeypatch):
    monkeypatch.setattr(settings,'stats_phone_fallback_enabled',True)
    monkeypatch.setattr(settings,'monitoring_enabled',True)
    aid,rows=await fixture_posts(auth_client,count=1)
    async with SessionMaker() as s:
        s.add(Post(account_id=UUID(aid),video_id=rows[0].video_id,status=PostStatus.scheduled,
            scheduled_time=datetime.now(UTC)+timedelta(minutes=2),caption='Synthetic future post'))
        await s.commit()
    collect=AsyncMock();monkeypatch.setattr(stats,'collect_account_stats',collect)
    await stats.collect_mobile_device_stats('METRICS_TEST')
    collect.assert_not_awaited()
    response=(await auth_client.get('/posts?status=published')).json()['items'][0]
    assert response['metricsStatus']=='WAITING_DEVICE' and 'публикации' in response['metricsMessage']


async def test_busy_race_waits_for_device_instead_of_failure_backoff(auth_client,monkeypatch):
    aid,rows=await fixture_posts(auth_client,count=1)
    async def phone(*args,**kwargs):
        async with SessionMaker() as s:
            s.add(VmosTask(id=-789,account_id=UUID(aid),pad_code='METRICS_TEST',operation='publish_direct',status='processing'))
            await s.commit()
        return {}
    monkeypatch.setattr(stats,'collect_phone_metrics',phone)
    await stats.collect_phone_posts(aid,rows,Platform.tiktok)
    async with SessionMaker() as s:
        p=await s.get(Post,rows[0].id);state=refresh.lane_state(p,'phone')
        assert state['status']=='WAITING'
        assert refresh.moment(state['next_attempt_at'])<datetime.now(UTC)+timedelta(minutes=1)


async def test_same_observation_keeps_freshness_without_duplicate_snapshots(auth_client):
    aid,rows=await fixture_posts(auth_client,count=1)
    for _ in range(2):await stats.persist_observation(aid,rows[0].id,{'views':0},'phone',lane='phone')
    async with SessionMaker() as s:
        assert await s.scalar(select(func.count()).select_from(PostMetricSnapshot))==1
        p=await s.get(Post,rows[0].id)
        assert p.stats_json['views']==0 and p.stats_json['metric_collected_at']['views']
