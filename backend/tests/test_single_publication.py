"""One selected preview schedules one real Post through the shared Scheduler."""
from copy import deepcopy
from datetime import datetime, timedelta, UTC
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, func

from app.db.base import SessionMaker
from app.db.models import Account, Post, StudioOutput, StudioOutputStatus, Video, VideoStatus
from app.db.auto_creative_models import CreativeFlow, FlowItem, CreativeDistribution
from app.services import auto_creatives as service
from app.services.ffmpeg import MediaInfo
from test_auto_creative_batch import fixture, request_data


async def one_request(data):
    request = await request_data(data)
    iid = str(data['items'][0])
    request.update(itemIds=[iid], previewOutputIds={iid: request['previewOutputIds'][iid]}, publish=True)
    day = (datetime.now(UTC) + timedelta(days=2)).date().isoformat()
    request['singlePublication'] = dict(accountId=str(data['account']), scheduledLocal=day+'T13:45:00',
        timezone='Europe/Moscow', caption='One video, one caption #test')
    return request


async def rendered(s, data, monkeypatch):
    monkeypatch.setattr(service.ff, 'probe', AsyncMock(return_value=MediaInfo(duration=20,width=1080,height=1920,video_codec='h264',audio_codec='aac')))
    monkeypatch.setattr(service.ff, 'run', AsyncMock(return_value=''))
    flow = await s.get(CreativeFlow, data['flow'])
    item = await s.get(FlowItem, data['items'][0])
    await service.advance_item(s, flow, item)
    output = await s.get(StudioOutput, item.output_id)
    video = Video(user_id=data['owner'],name='single final',status=VideoStatus.ready,duration_sec=20,
        structure_json={'studioOutputId':output.id,'creativeFlowId':str(flow.id)})
    s.add(video); await s.flush()
    output.video_id=video.id; output.output_path='test/final.mp4'; output.status=StudioOutputStatus.ready
    await s.commit()
    return flow, item, output


async def test_exact_slot_uses_shared_scheduler_without_changing_flow(auth_client, monkeypatch):
    data=await fixture(auth_client,monkeypatch);request=await one_request(data)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow'])
        # A single post does not need flow account groups, a daily window or randomization.
        pub={**flow.settings_json['publishingSettings'],'accountIds':[], 'windowStart':'20:00','windowEnd':'21:00','randomizeMinutes':20}
        flow.settings_json={**flow.settings_json,'publishingSettings':pub};await s.commit()
        before=deepcopy(flow.settings_json)
    async with SessionMaker() as s:
        project_id=(await s.get(FlowItem,data['items'][0])).project_id
    url=f"/studio/projects/{project_id}/schedule"
    response=await auth_client.post(url,json=request)
    assert response.status_code==202,response.text
    assert response.json()['rendering']==1
    again=await auth_client.post(url,json=request)
    assert again.status_code==202 and again.json()['rendering']==0,again.text
    async with SessionMaker() as s:
        assert (await s.get(CreativeFlow,data['flow'])).settings_json==before
        assert await s.scalar(select(func.count()).select_from(Post))==0
        for iid in data['items'][1:]:assert (await s.get(FlowItem,iid)).stage=='REVIEW'
        flow,item,output=await rendered(s,data,monkeypatch)
        await service.advance_item(s,flow,item)
        assert item.stage=='SCHEDULED',item.error_message
        post=await s.scalar(select(Post))
        expected=datetime.fromisoformat(request['singlePublication']['scheduledLocal']).replace(tzinfo=UTC)-timedelta(hours=3)
        assert service.utc(post.scheduled_time)==expected
        assert post.account_id==data['account'] and post.caption==request['singlePublication']['caption']
        assert (await s.get(Video,output.video_id)).structure_json['studioProjectId']==str(item.project_id)
        await service.publish_item(s,flow,item)
        assert await s.scalar(select(func.count()).select_from(Post))==1
        assert await s.scalar(select(func.count()).select_from(CreativeDistribution))==1


@pytest.mark.parametrize('change,code',[
    ({'scheduledLocal':'2020-01-01T12:00:00'},'PUBLICATION_TIME_PASSED'),
    ({'timezone':'No/Such_Zone'},'INVALID_TIMEZONE'),
    ({'scheduledLocal':'2028-03-26T02:30:00','timezone':'Europe/Berlin'},'INVALID_LOCAL_TIME'),
    ({'scheduledLocal':'2028-10-29T02:30:00','timezone':'Europe/Berlin'},'AMBIGUOUS_LOCAL_TIME'),
    ({'scheduledLocal':'2028-01-01T12:00:00+03:00'},'INVALID_LOCAL_TIME'),
])
async def test_invalid_date_never_approves_or_schedules(auth_client,monkeypatch,change,code):
    data=await fixture(auth_client,monkeypatch);request=await one_request(data)
    request['singlePublication'].update(change)
    response=await auth_client.post(f"/auto-creatives/flows/{data['flow']}/items/submit",json=request)
    assert response.status_code==422 and response.json()['code']==code,response.text
    async with SessionMaker() as s:
        assert (await s.get(FlowItem,data['items'][0])).stage=='REVIEW'
        assert await s.scalar(select(func.count()).select_from(Post))==0


async def test_collision_and_multiple_selection_are_rejected_atomically(auth_client,monkeypatch):
    data=await fixture(auth_client,monkeypatch);request=await one_request(data)
    expected=datetime.fromisoformat(request['singlePublication']['scheduledLocal']).replace(tzinfo=UTC)-timedelta(hours=3)
    async with SessionMaker() as s:
        video=Video(user_id=data['owner'],name='existing',status=VideoStatus.ready,duration_sec=20);s.add(video);await s.flush()
        existing=Post(account_id=data['account'],video_id=video.id,scheduled_time=expected,status='scheduled')
        s.add(existing);await s.commit();pid=existing.id
    url=f"/auto-creatives/flows/{data['flow']}/items/submit"
    response=await auth_client.post(url,json=request)
    assert response.status_code==422 and response.json()['code']=='PUBLICATION_TIME_CONFLICT',response.text
    many=await request_data(data);many.update(publish=True,singlePublication=request['singlePublication'])
    response=await auth_client.post(url,json=many)
    assert response.status_code==422 and response.json()['code']=='SINGLE_ITEM_REQUIRED',response.text
    async with SessionMaker() as s:
        assert (await s.get(FlowItem,data['items'][0])).stage=='REVIEW'
        assert service.utc((await s.get(Post,pid)).scheduled_time)==expected
        assert await s.scalar(select(func.count()).select_from(Post))==1


async def test_single_does_not_bypass_stale_preview_or_failed_qa(auth_client,monkeypatch):
    data=await fixture(auth_client,monkeypatch);request=await one_request(data)
    url=f"/auto-creatives/flows/{data['flow']}/items/submit"
    bad=deepcopy(request);bad['previewOutputIds'][str(data['items'][0])]=-1
    response=await auth_client.post(url,json=bad)
    assert response.status_code==409 and response.json()['code']=='CREATIVE_PREVIEW_STALE',response.text
    async with SessionMaker() as s:
        item=await s.get(FlowItem,data['items'][0]);item.qa_json={'status':'FAILED','errors':['bad file']};await s.commit()
    response=await auth_client.post(url,json=request)
    assert response.status_code==422 and response.json()['code']=='QA_FAILED',response.text


async def test_changing_accepted_target_is_rejected(auth_client,monkeypatch):
    data=await fixture(auth_client,monkeypatch);request=await one_request(data)
    url=f"/auto-creatives/flows/{data['flow']}/items/submit"
    assert (await auth_client.post(url,json=request)).status_code==202
    request['singlePublication']['caption']='Different accepted caption'
    response=await auth_client.post(url,json=request)
    assert response.status_code==409 and response.json()['code']=='PUBLICATION_ALREADY_SUBMITTED',response.text


async def test_elapsed_slot_can_be_reselected_without_a_second_render(auth_client,monkeypatch):
    data=await fixture(auth_client,monkeypatch);request=await one_request(data)
    url=f"/auto-creatives/flows/{data['flow']}/items/submit"
    assert (await auth_client.post(url,json=request)).status_code==202
    async with SessionMaker() as s:
        flow,item,output=await rendered(s,data,monkeypatch)
        # A long render must never silently move a chosen publication time.
        item.data_json={**item.data_json,'singlePublication':{**item.data_json['singlePublication'],
            'scheduledAt':(datetime.now(UTC)-timedelta(minutes=1)).isoformat()}}
        await s.commit()
        from app.core.errors import Invalid
        with pytest.raises(Invalid):await service.advance_item(s,flow,item)
        await s.refresh(item)
        item.stage='NEEDS_ATTENTION';item.error_message='Выбранное время прошло';await s.commit()
        oid=item.output_id
        assert await s.scalar(select(func.count()).select_from(Post))==0
    response=await auth_client.post(url,json=request)
    assert response.status_code==202,response.text
    assert response.json()['rendering']==0 and response.json()['scheduled']==1
    async with SessionMaker() as s:
        assert (await s.get(FlowItem,data['items'][0])).output_id==oid
        assert await s.scalar(select(func.count()).select_from(Post))==1


async def test_account_access_and_vmos_guard_remain_enforced(auth_client,monkeypatch):
    from app.core.config import settings
    from app.db.models import User
    from app.core.crypto import encrypt
    data=await fixture(auth_client,monkeypatch);request=await one_request(data)
    url=f"/auto-creatives/flows/{data['flow']}/items/submit"
    async with SessionMaker() as s:
        other=User(email='single-other@example.invalid',password_hash='unused',name='Other');s.add(other);await s.flush()
        account=Account(user_id=other.id,login='private',password_encrypted=encrypt('synthetic'),platform='tiktok',status='active')
        s.add(account);await s.commit();foreign=account.id
    request['singlePublication']['accountId']=str(foreign)
    assert (await auth_client.post(url,json=request)).status_code==404
    request['singlePublication']['accountId']=str(data['account'])
    monkeypatch.setattr(settings,'vmos_only_publishing',True)
    response=await auth_client.post(url,json=request)
    assert response.status_code==422,response.text
    async with SessionMaker() as s:
        assert (await s.get(FlowItem,data['items'][0])).stage=='REVIEW'
        assert await s.scalar(select(func.count()).select_from(Post))==0


@pytest.mark.parametrize('action',['edit','reject','banner','studio-edit'])
async def test_editing_or_rejecting_clears_previous_single_intent(auth_client,monkeypatch,action):
    from test_auto_creative_batch import placement
    data=await fixture(auth_client,monkeypatch)
    async with SessionMaker() as s:
        item=await s.get(FlowItem,data['items'][0]);project=item.project_id
        item.data_json={**item.data_json,'singlePublication':{'caption':'old request'},'scheduleAfterRender':True,'distributionSnapshot':{}}
        await s.commit()
    iid=data['items'][0]
    if action=='edit':response=await auth_client.patch(f'/auto-creatives/items/{iid}',json={'hookText':'Grounded fixture hook','ctaText':'Updated CTA','captionStyle':'NONE'})
    elif action=='reject':response=await auth_client.post(f'/auto-creatives/items/{iid}/reject')
    elif action=='studio-edit':response=await auth_client.patch(f'/studio/projects/{project}/variants/{iid}/editor',json={'ctaText':'Updated CTA'})
    else:response=await auth_client.post(f"/auto-creatives/flows/{data['flow']}/items/banner",json={'itemIds':[str(iid)],'banner':placement(data['banner'])})
    assert response.status_code in {200,202},response.text
    async with SessionMaker() as s:
        assert 'singlePublication' not in (await s.get(FlowItem,iid)).data_json
        assert await s.scalar(select(func.count()).select_from(Post))==0
