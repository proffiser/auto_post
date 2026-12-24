"""Calendar demand, owner boundaries and explicit strategy/calibration invariants."""
from datetime import UTC,datetime,timedelta
from uuid import uuid4,UUID
from unittest.mock import AsyncMock
import pytest
from pydantic import ValidationError
from sqlalchemy import select,func
from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import User,Account,AccountStatus,Platform,Post
from app.db.autopilot_models import ContentCampaign,AutoCreativeException,AutoCreativePlacement
from app.db.auto_creative_models import CreativeFlow,CreativeFlowJob,FlowItem
from app.schemas.autopilot import PublishSettings,AutopilotInput
from app.services.autopilot_schedule import plan_slots
from app.services.autopilot_config import configuration,demand_budget,state


def test_calendar_calculates_150_slots_and_keeps_windows_intervals_and_determinism():
    cfg=PublishSettings(posts_per_day=3,buffer_days=5,timezone='UTC',window_start='18:00',window_end='23:00',minimum_interval=90)
    accounts=[str(uuid4()) for _ in range(10)];now=datetime(2026,12,4,9,tzinfo=UTC)
    slots=plan_slots('fixture-flow',cfg,accounts,[],now=now)
    assert len(slots)==150
    assert slots==plan_slots('fixture-flow',cfg,accounts,[],now=now)
    for account in accounts:
        times=sorted(s.at for s in slots if s.account_id==account)
        assert len(times)==15 and all('18:00'<=v.strftime('%H:%M')<='23:00' for v in times)
        assert all(b-a>=timedelta(minutes=90) for a,b in zip(times,times[1:]))
        assert all(sum(v.date()==day for v in times)==3 for day in {v.date() for v in times})
    occupied=[{'accountId':s.account_id,'at':s.at,'status':'scheduled'} for s in slots]
    assert not plan_slots('fixture-flow',cfg,accounts,occupied,now=now)


def test_existing_other_flow_posts_consume_capacity_and_do_not_get_moved():
    cfg=PublishSettings(posts_per_day=3,buffer_days=3,timezone='UTC',randomize_minutes=0)
    now=datetime(2026,12,4,9,tzinfo=UTC)
    existing=[{'accountId':'account','at':datetime(2026,12,4,h,tzinfo=UTC),'status':'scheduled'} for h in (18,20,22)]
    before=[dict(p) for p in existing]
    slots=plan_slots('flow',cfg,['account'],existing,now=now)
    assert len(slots)==6 and all(s.at.day!=4 for s in slots) and existing==before


def test_impossible_window_is_rejected_rather_than_shrinking_the_gap():
    with pytest.raises(ValidationError):PublishSettings(posts_per_day=5,window_start='18:00',window_end='20:00',minimum_interval=90)


async def setup(client,monkeypatch):
    monkeypatch.setattr(settings,'auto_creatives_v2_enabled',True)
    monkeypatch.setattr(settings,'auto_creatives_v2_publishing_enabled',False)
    async with SessionMaker() as s:
        user=await s.scalar(select(User))
        account=Account(user_id=user.id,platform=Platform.instagram,login='fixture-instagram',password_encrypted='fixture',
            status=AccountStatus.active,classification_json={'campaign':'Travel','language':'ru','theme':'Lifestyle'},session_data={'fixture':True})
        s.add(account);await s.commit();aid=str(account.id)
    c=await client.post('/auto-creatives/campaigns',json={'name':'Travel','language':'ru','platforms':['instagram'],
        'complianceConfirmed':True,'allowedCtas':['Перейти в профиль']})
    assert c.status_code==201,c.text
    value={'version':2,'name':'Travel autopilot','campaignId':c.json()['id'],
        'strategy':{'topicDescription':'Спокойные путешествия, море, горы и прогулки','contentTypes':['LIFESTYLE']},
        'publishing':{'platforms':['instagram'],'accountIds':[aid],'timezone':'UTC'},'variantsPerIdea':3}
    response=await client.post('/auto-creatives/flows',json=value);assert response.status_code==201,response.text
    return value,response.json()


async def test_new_flow_uses_existing_flow_and_has_no_publication_side_effects(auth_client,monkeypatch):
    value,result=await setup(auth_client,monkeypatch)
    assert result['status']=='CONFIGURING' and result['trialOnly']
    assert result['buffer']['requiredCount']==15 and result['buffer']['missingCount']==15
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(result['id']))
        assert configuration(flow).variants_per_idea==3
        assert 0<demand_budget(flow,5)['video']<=6
        assert demand_budget(flow,1)['targetPassSources']<demand_budget(flow,5)['targetPassSources']
        assert await s.scalar(select(func.count()).select_from(Post))==0
        assert await s.scalar(select(func.count()).select_from(AutoCreativePlacement))==0


async def test_strategy_confirmation_is_explicit_stale_safe_and_does_not_skip_calibration(auth_client,monkeypatch):
    value,result=await setup(auth_client,monkeypatch);fid=result['id']
    from app.services import creative_search
    async def model(cls,*args,**kwargs):
        return cls(summary='Атмосферные путешествия с плавной музыкой и выразительными кадрами',suitable=['Пейзажи и прогулки'],
            excluded=['Новости и обзоры'],visual_style='Сохранить плавность кадров и музыки',clarification=[])
    monkeypatch.setattr(creative_search,'ask_model',model)
    assert (await auth_client.post(f'/auto-creatives/flows/{fid}/start')).status_code==422
    preview=await auth_client.post(f'/auto-creatives/flows/{fid}/strategy/preview');assert preview.status_code==200,preview.text
    result=await auth_client.post(f'/auto-creatives/flows/{fid}/strategy/confirm',json={'inputHash':preview.json()['inputHash']})
    assert result.status_code==200 and result.json()['confirmed']
    response=await auth_client.post(f'/auto-creatives/flows/{fid}/start');assert response.status_code==200,response.text
    async with SessionMaker() as s:
        assert await s.scalar(select(func.count()).select_from(Post))==0
        jobs=list(await s.scalars(select(CreativeFlowJob).where(CreativeFlowJob.creative_flow_id==UUID(fid))))
        assert len(jobs)==1 and jobs[0].stage=='AUTOPILOT_RECONCILE'
    await auth_client.post(f'/auto-creatives/flows/{fid}/pause')
    value['strategy']['topicDescription']='Другая тематика: городские кафе и завтраки'
    assert (await auth_client.patch(f'/auto-creatives/flows/{fid}',json=value)).status_code==200
    stale=await auth_client.post(f'/auto-creatives/flows/{fid}/strategy/confirm',json={'inputHash':preview.json()['inputHash']})
    assert stale.status_code==409


async def test_automatic_modes_do_not_bypass_the_global_switch_or_calibration(auth_client,monkeypatch):
    value,result=await setup(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(result['id']));v=configuration(flow)
        from app.services.autopilot_config import update_state,strategy_hash
        new=v.model_copy(update={'approval_mode':'AUTO'})
        update_state(flow,configuration=new.model_dump(mode='json',by_alias=True),confirmedStrategyHash=strategy_hash(new))
        await s.commit()
    response=await auth_client.post(f'/auto-creatives/flows/{result["id"]}/start')
    assert response.status_code==422 and response.json()['code']=='AUTOPILOT_AUTO_NOT_READY'
    async with SessionMaker() as s:assert await s.scalar(select(func.count()).select_from(Post))==0


async def test_foreign_campaign_cannot_be_bound_to_a_flow(auth_client,monkeypatch):
    value,result=await setup(auth_client,monkeypatch)
    async with SessionMaker() as s:
        stranger=User(email='stranger@example.com',password_hash='fixture',name='Stranger');s.add(stranger);await s.flush()
        campaign=ContentCampaign(user_id=stranger.id,name='Private',name_key='private',settings_json={'name':'Private'})
        s.add(campaign);await s.commit();foreign=str(campaign.id)
    value['campaignId']=foreign
    response=await auth_client.post('/auto-creatives/flows',json=value)
    assert response.status_code==404


async def test_migration_uses_saved_studio_platform_and_theme_instead_of_stale_flow(auth_client,monkeypatch):
    from test_auto_creatives import seed
    from app.db.models import StudioProject
    owner,account,asset,fid=await seed(auth_client)
    monkeypatch.setattr(settings,'auto_creatives_v2_enabled',True)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid);flow.status='PAUSED'
        project=StudioProject(user_id=owner,name='Actual Instagram channel',settings_json={'workflowVersion':1,'creativeFlowId':str(fid),
            'workflow':{'name':'Actual Instagram channel','platforms':['instagram'],
                'searchBrief':{'topicDescription':'Спокойные путешествия и эстетические прогулки','desiredContentTypes':['LIFESTYLE']},
                'publishingSettings':{'accountIds':[]}}})
        s.add(project);await s.commit()
    response=await auth_client.get(f'/auto-creatives/flows/{fid}/migration-preview')
    assert response.status_code==200,response.text
    value=response.json()['configuration']
    assert value['publishing']['platforms']==['instagram']
    assert value['strategy']['topicDescription']=='Спокойные путешествия и эстетические прогулки'
    assert not value['strategy']['sourceRightsConfirmed']
    async with SessionMaker() as s:
        assert auto_config(await s.get(CreativeFlow,fid)).platforms==['tiktok']


def auto_config(flow):
    from app.services.auto_creatives import config
    return config(flow)


async def test_null_campaign_labels_do_not_create_a_literal_none_campaign(auth_client,monkeypatch):
    monkeypatch.setattr(settings,'auto_creatives_v2_enabled',True)
    async with SessionMaker() as s:
        owner=await s.scalar(select(User))
        s.add(Account(user_id=owner.id,platform='tiktok',login='no-campaign',password_encrypted='fixture',classification_json={'campaign':None}))
        await s.commit()
    result=await auth_client.get('/auto-creatives/campaigns')
    assert result.status_code==200 and result.json()['items']==[]
