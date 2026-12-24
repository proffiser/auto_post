from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import select

from app.db.base import SessionMaker
from app.db.models import Account, VmosTask
from app.services.vmos_availability import estimate_availability
from app.services import vmos_tasks, vmos_tiktok
from app.services.vmos_phone_tiktok import TikTokPhone, WarmupInterrupted


@pytest.fixture
async def account(auth_client):
    response = await auth_client.post('/accounts',json={'platform':'tiktok','username':'eta_account',
        'password':'Synthetic','publishVia':'browser','vmosPadCode':'ETA-PAD'})
    assert response.status_code==201,response.text
    return UUID(response.json()['id'])


def active(aid, now, operation='warmup_direct', **kwargs):
    return VmosTask(id=-100,account_id=aid,pad_code='ETA-PAD',operation=operation,
                    status='processing',created_at=now-timedelta(minutes=5),**kwargs)


@pytest.mark.parametrize('overdue',[False,True])
async def test_planned_finish_is_approximate_and_overdue_is_not_free(account,overdue):
    now=datetime.now(UTC)
    task=active(account,now,result_json={'estimated_finish_at':(now+timedelta(seconds=-30 if overdue else 180)).isoformat()})
    async with SessionMaker() as s:
        s.add(task);await s.commit()
        estimate=await estimate_availability(s,'ETA-PAD',task,now=now)
        assert estimate['estimateKind']=='planned' and estimate['estimateOverdue']==overdue
        assert estimate['estimatedRemainingSeconds']==(None if overdue else 180)
        assert task.status=='processing'


async def test_manual_control_renewable_expiry_is_not_a_release_time(account):
    now=datetime.now(UTC)
    task=active(account,now,'live_control',phase='browser',result_json={'purpose':'account_view','expires_at':(now+timedelta(seconds=45)).isoformat()})
    async with SessionMaker() as s:
        result=await estimate_availability(s,'ETA-PAD',task,now=now)
        assert result['estimatedAvailableAt'] is None and result['estimateKind']=='unknown'


async def test_metrics_budget_excludes_reservation_cleanup_buffer(account):
    now=datetime.now(UTC)
    task=active(account,now,'live_control',phase='collecting_metrics',result_json={'purpose':'stats_collection','expires_at':(now+timedelta(seconds=180)).isoformat()})
    async with SessionMaker() as s:
        result=await estimate_availability(s,'ETA-PAD',task,now=now)
        assert result['estimateKind']=='limit' and result['estimatedRemainingSeconds']==120


async def test_publication_history_ignores_other_phones_failed_and_invalid_durations(account):
    now=datetime.now(UTC)
    task=active(account,now,'publish_direct')
    async with SessionMaker() as s:
        for index,(duration,status,pad) in enumerate([(600,'success','ETA-PAD'),(720,'success','ETA-PAD'),
            (900,'uncertain','ETA-PAD'),(5,'success','ETA-PAD'),(6000,'success','ETA-PAD'),
            (15,'failed','ETA-PAD'),(10,'success','OTHER')]):
            start=now-timedelta(days=1,minutes=index)
            s.add(VmosTask(id=-200-index,account_id=account,pad_code=pad,operation='publish_direct',
                status=status,created_at=start,finished_at=start+timedelta(seconds=duration)))
        await s.commit()
        result=await estimate_availability(s,'ETA-PAD',task,now=now)
        assert result['estimateKind']=='history' and result['estimatedRemainingSeconds']==600
        forecast=await estimate_availability(s,'ETA-PAD',None,now=now,scheduled_publication=now+timedelta(minutes=2))
        assert forecast['estimatedRemainingSeconds']==1020
        overdue=await estimate_availability(s,'ETA-PAD',None,now=now,scheduled_publication=now-timedelta(minutes=2))
        assert overdue['estimatedAvailableAt'] is None


async def test_insufficient_samples_and_bad_plan_do_not_invent_eta(account):
    now=datetime.now(UTC)
    task=active(account,now,result_json={'estimated_finish_at':'broken'})
    async with SessionMaker() as s:
        result=await estimate_availability(s,'ETA-PAD',task,now=now)
        assert result['estimateKind']=='unknown' and result['estimatedRemainingSeconds'] is None
        free=await estimate_availability(s,'ETA-PAD',None,now=now)
        assert free['estimateKind']=='free'


async def test_actual_warmup_start_persists_plan_visible_to_waiting_operator(auth_client,account,monkeypatch):
    @asynccontextmanager
    async def client():yield object()
    class Phone:
        def __init__(self,*args,**kwargs):pass
        async def warmup(self,**kwargs):
            await kwargs['on_started'](datetime.now(UTC),kwargs['duration_seconds'])
            status=(await auth_client.get(f'/accounts/{account}/vmos/live/status')).json()
            assert status['busy'] and status['estimateKind']=='planned'
            assert status['estimatedRemainingSeconds']>kwargs['duration_seconds']
            return 301,1,0
    monkeypatch.setattr(vmos_tiktok,'client',client);monkeypatch.setattr(vmos_tasks,'TikTokPhone',Phone)
    async with SessionMaker() as s:
        s.add(active(account,datetime.now(UTC)));await s.commit()
    await vmos_tasks.run_direct_warmup(-100,duration_seconds=300)
    async with SessionMaker() as s:
        task=await s.get(VmosTask,-100)
        assert task.status=='success' and task.result_json['planned_duration_seconds']==300
    status=(await auth_client.get(f'/accounts/{account}/vmos/live/status')).json()
    assert not status['busy'] and status['estimateKind']=='free'


async def test_native_warmup_announces_start_only_after_feed_opens(monkeypatch):
    phone=TikTokPhone(object(),'ETA-PAD','qa')
    events=[]
    async def feed():events.append('feed')
    async def started(at,duration):
        assert events==['feed'] and duration==300 and at.tzinfo is not None
        events.append('started')
    async def due():return True
    monkeypatch.setattr(phone,'open_feed',feed)
    with pytest.raises(WarmupInterrupted):
        await phone.warmup(video_count=20,duration_seconds=300,stop_if=due,on_started=started)
    assert events==['feed','started']
