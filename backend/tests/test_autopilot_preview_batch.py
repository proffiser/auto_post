"""A visible trial action reuses previews and never changes the publisher it came from."""
import copy
from datetime import timedelta
from uuid import UUID,uuid4
from unittest.mock import AsyncMock
import pytest
from sqlalchemy import select,func
from app.db.base import SessionMaker
from app.db.models import Post,Account,Video,User,utcnow
from app.db.auto_creative_models import CreativeFlow,CreativeFlowJob
from app.db.autopilot_models import AutoCreativePlacement,ContentCampaign
from app.services.autopilot_config import configuration,state,update_state,strategy_hash
from test_autopilot_preview_mode import setup_preview


async def parent_flow(client,monkeypatch,*,preview=False):
    value,data=await setup_preview(client,monkeypatch)
    async with SessionMaker() as s:
        parent=await s.get(CreativeFlow,UUID(data['id']));cfg=configuration(parent)
        if not preview:cfg=cfg.model_copy(update={'publishing':cfg.publishing.model_copy(update={'mode':'PUBLISH'})})
        update_state(parent,configuration=cfg.model_dump(mode='json',by_alias=True),confirmedStrategyHash=strategy_hash(cfg),interpretationHash=strategy_hash(cfg),
            interpretation={'summary':'Спокойные прогулки в горах','suitable':['Природа'],'excluded':['Новости'],'visual_style':'Плавные планы','clarification':[]})
        parent.status='ACTIVE';await s.commit()
    return data['id']


async def test_active_publisher_gets_five_preview_only_videos_without_account_or_strategy_ai(auth_client,monkeypatch):
    from app.services import creative_search,autopilot_accounts
    model=AsyncMock(side_effect=AssertionError('The confirmed topic must not be interpreted again'))
    refresh=AsyncMock(side_effect=AssertionError('The trial must not touch the live phone'))
    monkeypatch.setattr(creative_search,'ask_model',model);monkeypatch.setattr(autopilot_accounts,'refresh_selected_devices',refresh)
    fid=await parent_flow(auth_client,monkeypatch)
    async with SessionMaker() as s:
        f=await s.get(CreativeFlow,UUID(fid));before=copy.deepcopy(state(f)['configuration']);confirmed=state(f)['confirmedStrategyHash']
        account=Account(user_id=f.user_id,platform='instagram',login='live-fixture',password_encrypted='fixture')
        video=Video(user_id=f.user_id,name='Existing scheduled fixture');s.add_all([account,video]);await s.flush()
        post=Post(account_id=account.id,video_id=video.id,caption='Existing caption',scheduled_time=utcnow()+timedelta(hours=5))
        s.add(post);await s.commit();post_id=post.id;planned=post.scheduled_time
    response=await auth_client.post(f'/auto-creatives/flows/{fid}/preview-batch',json={'count':5});assert response.status_code==200,response.text
    child=response.json();assert child['id']!=fid and child['previewParentFlowId']==fid
    assert child['runtimeActive'] and child['configuration']['publishing']['mode']=='PREVIEW_ONLY'
    assert not child['accounts'] and child['buffer']['requiredCount']==5 and child['trialOnly']
    assert child['configuration']['variantsPerIdea']==1
    async with SessionMaker() as s:
        f=await s.get(CreativeFlow,UUID(fid));assert f.status=='ACTIVE' and state(f)['configuration']==before
        assert state(f)['confirmedStrategyHash']==confirmed
        assert await s.scalar(select(func.count()).select_from(Post))==1
        post=await s.get(Post,post_id)
        assert post.status.value=='scheduled' and post.caption=='Existing caption'
        assert post.scheduled_time.replace(tzinfo=None)==planned.replace(tzinfo=None)
        assert await s.scalar(select(func.count()).select_from(AutoCreativePlacement))==0
    model.assert_not_awaited();refresh.assert_not_awaited()


async def test_repeat_click_reuses_the_same_workspace_and_does_not_queue_another_start(auth_client,monkeypatch):
    fid=await parent_flow(auth_client,monkeypatch)
    first=(await auth_client.post(f'/auto-creatives/flows/{fid}/preview-batch',json={'count':5})).json()
    second=await auth_client.post(f'/auto-creatives/flows/{fid}/preview-batch',json={'count':5});assert second.status_code==200,second.text
    assert second.json()['id']==first['id']
    async with SessionMaker() as s:
        assert await s.scalar(select(func.count()).select_from(CreativeFlow))==2
        assert await s.scalar(select(func.count()).select_from(CreativeFlowJob))==1


async def test_more_previews_extend_existing_work_without_changing_the_confirmed_topic(auth_client,monkeypatch):
    fid=await parent_flow(auth_client,monkeypatch)
    first=(await auth_client.post(f'/auto-creatives/flows/{fid}/preview-batch',json={'count':3})).json()
    second=await auth_client.post(f'/auto-creatives/flows/{fid}/preview-batch',json={'count':5});assert second.status_code==200,second.text
    assert second.json()['id']==first['id'] and second.json()['buffer']['requiredCount']==5
    assert second.json()['strategyState']['confirmed']
    smaller=await auth_client.post(f'/auto-creatives/flows/{fid}/preview-batch',json={'count':3})
    assert smaller.status_code==200 and smaller.json()['configuration']['publishing']['previewCount']==5


async def test_preview_only_parent_is_reused_directly(auth_client,monkeypatch):
    fid=await parent_flow(auth_client,monkeypatch,preview=True)
    result=await auth_client.post(f'/auto-creatives/flows/{fid}/preview-batch',json={'count':5});assert result.status_code==200,result.text
    assert result.json()['id']==fid and result.json()['buffer']['requiredCount']==5
    async with SessionMaker() as s:assert await s.scalar(select(func.count()).select_from(CreativeFlow))==1


@pytest.mark.parametrize('count',[0,11,2.5,True])
async def test_count_is_bounded_before_any_work_is_created(auth_client,monkeypatch,count):
    fid=await parent_flow(auth_client,monkeypatch)
    result=await auth_client.post(f'/auto-creatives/flows/{fid}/preview-batch',json={'count':count});assert result.status_code==422
    async with SessionMaker() as s:assert await s.scalar(select(func.count()).select_from(CreativeFlow))==1


@pytest.mark.parametrize('reason',['unconfirmed','stale_interpretation','clarification','budget','campaign','archived'])
async def test_trial_does_not_bypass_confirmation_limits_or_campaign_changes(auth_client,monkeypatch,reason):
    fid=await parent_flow(auth_client,monkeypatch)
    async with SessionMaker() as s:
        f=await s.get(CreativeFlow,UUID(fid))
        if reason=='unconfirmed':update_state(f,confirmedStrategyHash=None)
        elif reason=='stale_interpretation':update_state(f,interpretationHash='old')
        elif reason=='clarification':update_state(f,interpretation={**state(f)['interpretation'],'clarification':['Уточните тему']})
        elif reason=='budget':update_state(f,aiControlPause={'code':'AI_BUDGET_EXCEEDED'})
        elif reason=='archived':f.status='ARCHIVED'
        else:
            c=await s.get(ContentCampaign,configuration(f).campaign_id);c.settings_json={**c.settings_json,'language':'en'}
        await s.commit()
    result=await auth_client.post(f'/auto-creatives/flows/{fid}/preview-batch',json={'count':5});assert result.status_code==422,result.text
    async with SessionMaker() as s:assert await s.scalar(select(func.count()).select_from(CreativeFlow))==1


async def test_provider_backoff_is_preserved_instead_of_buying_another_unavailable_search(auth_client,monkeypatch):
    fid=await parent_flow(auth_client,monkeypatch);until=utcnow()+timedelta(hours=1)
    async with SessionMaker() as s:
        f=await s.get(CreativeFlow,UUID(fid));update_state(f,providerUnavailableUntil=until.isoformat());await s.commit()
    response=await auth_client.post(f'/auto-creatives/flows/{fid}/preview-batch',json={'count':5});assert response.status_code==200,response.text
    async with SessionMaker() as s:
        f=await s.get(CreativeFlow,UUID(response.json()['id']));assert state(f)['providerUnavailableUntil']==until.isoformat()


async def test_another_owners_flow_cannot_be_used_as_a_preview_source(auth_client,monkeypatch):
    fid=await parent_flow(auth_client,monkeypatch)
    async with SessionMaker() as s:
        original=await s.get(CreativeFlow,UUID(fid))
        other=User(name='Other fixture',email=uuid4().hex+'@fixture.invalid',password_hash='fixture');s.add(other);await s.flush()
        foreign=CreativeFlow(user_id=other.id,name='Private fixture',settings_json=copy.deepcopy(original.settings_json),status='DRAFT');s.add(foreign);await s.commit();other_id=foreign.id
    result=await auth_client.post(f'/auto-creatives/flows/{other_id}/preview-batch',json={'count':5})
    assert result.status_code==404
    async with SessionMaker() as s:
        assert await s.scalar(select(func.count()).select_from(CreativeFlow))==2
        assert await s.scalar(select(func.count()).select_from(CreativeFlowJob))==0
