"""Channel instructions, consent and publication isolation on existing flows."""
import json
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import UUID,uuid4
import pytest
from sqlalchemy import select,func
from app.db.base import SessionMaker
from app.db.models import Account,CreativeCandidate,Post,StudioProject,StudioMediaJob,User,Platform
from app.db.auto_creative_models import CreativeFlow,FlowItem,CreativeFlowJob
from app.services import studio_channel_profile as profile,auto_creatives as auto
from app.services.studio_workflow_contract import read_workflow
from test_studio_caption import setup as caption_fixture

def interpretation():
    return {'summary':'Спокойный лайфстайл: дорога, закаты и выразительные кадры повседневной жизни.',
        'suitable':['Атмосферные сцены путешествий','Понятные красивые кадры повседневной жизни'],
        'excluded':['Новости и обзоры'],'visual_style':'Спокойная камера, связные сцены без обрыва речи',
        'content_types':['OTHER'],'negative_keywords':['tutorial'],'clarification':[]}


async def setup(client,monkeypatch,sources=()):
    data,_,_=await caption_fixture(client,monkeypatch)
    monkeypatch.setattr(auto,'enqueue',AsyncMock())
    async with SessionMaker() as s:
        item=await s.get(FlowItem,data['items'][0]);pid=item.project_id
        account=await s.get(Account,data['account']);account.platform=Platform.instagram;await s.commit()
    workflow={'name':'Lifestyle channel fixture','sourceMode':'SEARCH','platforms':['instagram'],'autoRepeat':True,
        'channelProfile':{'description':'Атмосферные видео путешествий, дорога, море и закаты','audience':'Любители спокойных путешествий',
            'positiveExamples':[{'itemId':str(data['items'][0]),'comment':'Нравится настроение и дорога'}],
            'negativeExamples':[{'comment':'Не нужны новости и реклама'}],'sourceChannelIds':list(sources)},
        'publishingSettings':{'accountIds':[str(data['account'])],'autoDescription':True,'windowStart':'00:01','windowEnd':'23:59','timezone':'UTC','randomizeMinutes':0},
        'variantSettings':{'minSeconds':15,'maxSeconds':30}}
    response=await client.patch(f'/studio/projects/{pid}/workflow',json=workflow);assert response.status_code==200,response.text
    return {**data,'project':pid,'workflow':workflow},f'/studio/projects/{pid}/channel-profile'


def fake_model(monkeypatch,seen=None):
    async def model(cls,name,content,instructions,**kwargs):
        if seen is not None:seen.append(json.loads(content[0]['text']))
        result=cls(**interpretation());kwargs['validate'](result);return result
    monkeypatch.setattr(profile,'ask_model',model)


async def confirmed(client,monkeypatch,sources=()):
    data,url=await setup(client,monkeypatch,sources);fake_model(monkeypatch)
    result=await client.post(url+'/understand');assert result.status_code==200,result.text
    response=await client.post(url+'/confirm',json={'inputHash':result.json()['inputHash'],'sourceRightsConfirmed':bool(sources)})
    assert response.status_code==200,response.text
    return data,url,response.json()


async def test_rules_use_observed_examples_and_persist_without_activation(auth_client,monkeypatch):
    data,url=await setup(auth_client,monkeypatch);seen=[];fake_model(monkeypatch,seen)
    result=await auth_client.post(url+'/understand');assert result.status_code==200,result.text
    assert seen[0]['examples']['positive'][0]['basis']=='ANALYZED_VIDEO'
    assert seen[0]['examples']['negative'][0]['basis']=='USER_PREFERENCE'
    assert not result.json()['confirmed'] and not result.json()['active']
    approved=await auth_client.post(url+'/confirm',json={'inputHash':result.json()['inputHash']})
    assert approved.status_code==200 and approved.json()['confirmed'],approved.text
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);project=await s.get(StudioProject,data['project'])
        assert 'Атмосферные сцены' in flow.settings_json['searchBrief']['topicDescription']
        assert 'Новости' in flow.settings_json['searchBrief']['negativeDescription']
        assert not await profile.may_repeat(s,flow,project,read_workflow(project,flow))
        assert await s.scalar(select(func.count()).select_from(Post))==0


async def test_changed_text_cannot_confirm_old_interpretation(auth_client,monkeypatch):
    data,url=await setup(auth_client,monkeypatch);fake_model(monkeypatch)
    result=(await auth_client.post(url+'/understand')).json()
    changed=deepcopy(data['workflow']);changed['channelProfile']['description']='Другой канал про городские кафе и завтраки'
    assert (await auth_client.patch(f"/studio/projects/{data['project']}/workflow",json=changed)).status_code==200
    response=await auth_client.post(url+'/confirm',json={'inputHash':result['inputHash']})
    assert response.status_code==409 and response.json()['code']=='CHANNEL_PROFILE_STALE'


async def test_trial_is_idempotent_and_never_activates_publishing(auth_client,monkeypatch):
    data,url,state=await confirmed(auth_client,monkeypatch)
    a=await auth_client.post(url+'/trial?retry=true');b=await auth_client.post(url+'/trial?retry=true')
    assert a.status_code==202 and b.status_code==202,a.text
    assert a.json()['jobId']==b.json()['jobId'] and not a.json()['publicationAllowed']
    async with SessionMaker() as s:
        project=await s.get(StudioProject,data['project']);assert profile.current(project)['trialOnly']
        assert not profile.current(project)['active']
        assert await s.scalar(select(func.count()).select_from(CreativeFlowJob).where(CreativeFlowJob.stage=='DISCOVERY'))==1
        assert await s.scalar(select(func.count()).select_from(Post))==0


async def test_activate_requires_preview_confirmation_and_one_instagram_account(auth_client,monkeypatch):
    data,url,state=await confirmed(auth_client,monkeypatch)
    response=await auth_client.post(url+'/activate',json={'mode':'ASSISTED'})
    assert response.status_code==422 and response.json()['code']=='CHANNEL_TRIAL_REVIEW_REQUIRED',response.text
    response=await auth_client.post(url+'/activate',json={'mode':'ASSISTED','previewsConfirmed':True})
    assert response.status_code==200 and response.json()['active'] and response.json()['trialOnly'],response.text
    async with SessionMaker() as s:
        project=await s.get(StudioProject,data['project']);flow=await s.get(CreativeFlow,data['flow'])
        assert await profile.may_repeat(s,flow,project,read_workflow(project,flow))


async def test_trial_blocks_old_scheduler_submission_before_render(auth_client,monkeypatch):
    from test_single_publication import one_request
    data,url,state=await confirmed(auth_client,monkeypatch)
    response=await auth_client.post(f"/studio/projects/{data['project']}/schedule",json=await one_request(data))
    assert response.status_code==422 and response.json()['code']=='CHANNEL_TRIAL_ONLY',response.text
    async with SessionMaker() as s:
        assert (await s.get(FlowItem,data['items'][0])).stage=='REVIEW'
        assert await s.scalar(select(func.count()).select_from(Post))==0


async def test_failed_auto_activation_rolls_back_configuration(auth_client,monkeypatch):
    data,url,state=await confirmed(auth_client,monkeypatch,sources=['UC'+'a'*22])
    async with SessionMaker() as s:before=deepcopy((await s.get(CreativeFlow,data['flow'])).settings_json)
    response=await auth_client.post(url+'/activate',json={'mode':'AUTO','previewsConfirmed':True})
    assert response.status_code==422,response.text
    async with SessionMaker() as s:assert (await s.get(CreativeFlow,data['flow'])).settings_json==before


async def test_source_consent_is_explicit_scoped_and_revocable(auth_client,monkeypatch):
    channel='UC'+'a'*22
    data,url=await setup(auth_client,monkeypatch,sources=[channel]);fake_model(monkeypatch)
    result=(await auth_client.post(url+'/understand')).json()
    denied=await auth_client.post(url+'/confirm',json={'inputHash':result['inputHash']})
    assert denied.status_code==422 and denied.json()['code']=='SOURCE_CHANNEL_RIGHTS_REQUIRED'
    assert (await auth_client.post(url+'/confirm',json={'inputHash':result['inputHash'],'sourceRightsConfirmed':True})).status_code==200
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow'])
        candidates=[CreativeCandidate(user_id=data['owner'],provider='youtube',provider_reference_id=str(uuid4()),url='https://example.invalid/video',title='Synthetic source',channel_id=cid,metadata_json=meta) for cid,meta in [(channel,{}),('UC'+'b'*22,{}),(channel,{'rightsStatus':'BLOCKED'})]]
        s.add_all(candidates);await s.flush()
        for c in candidates:await profile.apply_source_consent(s,flow,c)
        assert candidates[0].metadata_json['rightsStatus']=='USER_CONFIRMED'
        assert 'rightsStatus' not in candidates[1].metadata_json
        assert candidates[2].metadata_json['rightsStatus']=='BLOCKED'
        await s.commit();await profile.require_source_consent(s,candidates[0])
        project=await s.get(StudioProject,data['project']);wf=read_workflow(project,flow).model_dump(mode='json',by_alias=True)
        wf['channelProfile']['sourceChannelIds']=[]
        project.settings_json={**project.settings_json,'workflow':wf};await s.commit()
        from app.core.errors import Invalid
        with pytest.raises(Invalid):await profile.require_source_consent(s,candidates[0])


async def test_background_caption_is_grounded_cached_and_stale_text_is_blocked(auth_client,monkeypatch):
    from app.services import studio_channel_jobs as jobs
    from test_studio_caption import model_stub
    from app.core.errors import Invalid
    data,url,state=await confirmed(auth_client,monkeypatch);seen=[];model_stub(monkeypatch,seen)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);item=await s.get(FlowItem,data['items'][0])
        first=await jobs.queue_caption(s,flow,item);await s.commit()
        repeated=await jobs.queue_caption(s,flow,item)
        assert first['jobId']==repeated['jobId']
        job=await s.get(CreativeFlowJob,UUID(first['jobId']))
        await jobs.run_caption(s,flow,item,job)
        assert seen[0]['platform']=='instagram' and 'EXCLUDED PRIVATE CONTENT' not in json.dumps(seen)
        account=await s.get(Account,data['account']);publishing=auto.config(flow).publishing_settings
        text=await jobs.publication_caption(s,flow,item,account,publishing,'fallback')
        assert 'закату' in text and item.data_json['publicationCaption']['status']=='READY'
        assert (await jobs.queue_caption(s,flow,item))['status']=='READY'
        item.preview_output_id+=999
        with pytest.raises(Invalid) as exc:await jobs.publication_caption(s,flow,item,account,publishing,'fallback')
        assert exc.value.code=='PUBLICATION_CAPTION_NOT_READY'
        assert await s.scalar(select(func.count()).select_from(Post))==0


async def test_caption_failure_requires_explicit_retry_and_preserves_qa(auth_client,monkeypatch):
    from app.services import studio_channel_jobs as jobs,studio_caption
    data,url,state=await confirmed(auth_client,monkeypatch)
    monkeypatch.setattr(studio_caption,'generate',AsyncMock(side_effect=RuntimeError('synthetic unavailable')))
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);item=await s.get(FlowItem,data['items'][0]);before=deepcopy(item.qa_json)
        record=await jobs.queue_caption(s,flow,item);await s.commit()
        job=await s.get(CreativeFlowJob,UUID(record['jobId']))
        with pytest.raises(RuntimeError):await jobs.run_caption(s,flow,item,job)
        job.status='FAILED';await s.commit()  # The shared run_job records terminal failure.
        assert (await jobs.queue_caption(s,flow,item))['status']=='FAILED'
        retry=await jobs.queue_caption(s,flow,item,retry=True)
        assert retry['jobId']!=record['jobId'] and item.qa_json==before


async def test_auto_selects_one_from_completed_series_without_bypassing_qa(auth_client,monkeypatch):
    from app.services import studio_channel_jobs as jobs
    from app.core.config import settings
    data,url,state=await confirmed(auth_client,monkeypatch)
    monkeypatch.setattr(settings,'auto_creatives_auto_enabled',True)
    queued=AsyncMock();monkeypatch.setattr(jobs,'queue_caption',queued)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);flow.settings_json={**flow.settings_json,'executionMode':'AUTO'}
        project=await s.get(StudioProject,data['project']);project.settings_json={**project.settings_json,'channelSetup':{**project.settings_json['channelSetup'],'active':True,'trialOnly':False}}
        parent=FlowItem(creative_flow_id=flow.id,dedup_key='channel-parent',kind='IDEA',stage='SELECTED',data_json={})
        s.add(parent);await s.flush()
        items=[await s.get(FlowItem,iid) for iid in data['items']]
        for i in items:i.parent_id=parent.id;i.qa_json={'status':'PASSED','errors':[],'warnings':[]}
        items[-1].stage='CREATING';await s.commit()
        await jobs.on_preview_ready(s,flow,items[0]);queued.assert_not_awaited()
        items[-1].stage='REVIEW';items[0].qa_json={'status':'WARNINGS','errors':[],'warnings':['Needs review']};await s.commit()
        await jobs.on_preview_ready(s,flow,items[-1]);await jobs.on_preview_ready(s,flow,items[-2])
        assert queued.await_count==1 and queued.call_args.args[2].id!=items[0].id
        assert parent.data_json['channelAutoSelectedVariant']


async def test_group_members_cannot_expand_single_channel_publication(auth_client,monkeypatch):
    from app.core.crypto import encrypt
    data,url,state=await confirmed(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow'])
        second=Account(user_id=data['owner'],login='other-channel-fixture',platform=Platform.instagram,status='active',password_encrypted=encrypt('synthetic'))
        s.add(second);await s.flush()
        pub={**flow.settings_json['publishingSettings'],'accountIds':[str(data['account']),str(second.id)]}
        flow.settings_json={**flow.settings_json,'publishingSettings':pub};await s.commit()
        assert [a.id for a in await auto.accounts_for(s,flow)]==[data['account']]


async def test_background_description_reaches_existing_scheduler_once(auth_client,monkeypatch):
    from app.services import studio_channel_jobs as jobs
    from test_studio_caption import model_stub
    from test_single_publication import rendered
    from test_auto_creative_batch import request_data
    data,url,state=await confirmed(auth_client,monkeypatch);model_stub(monkeypatch,[])
    async with SessionMaker() as s:
        project=await s.get(StudioProject,data['project']);project.settings_json={**project.settings_json,'channelSetup':{**project.settings_json['channelSetup'],'active':True,'trialOnly':False}}
        flow=await s.get(CreativeFlow,data['flow']);item=await s.get(FlowItem,data['items'][0])
        record=await jobs.queue_caption(s,flow,item);await s.commit()
        await jobs.run_caption(s,flow,item,await s.get(CreativeFlowJob,UUID(record['jobId'])))
    request=await request_data(data);iid=str(data['items'][0]);request.update(itemIds=[iid],previewOutputIds={iid:request['previewOutputIds'][iid]},publish=True)
    response=await auth_client.post(f"/studio/projects/{data['project']}/schedule",json=request)
    assert response.status_code==202,response.text
    async with SessionMaker() as s:
        flow,item,output=await rendered(s,data,monkeypatch)
        await auto.advance_item(s,flow,item)
        post=await s.scalar(select(Post));assert post and 'закату' in post.caption
        assert post.account_id==data['account'] and item.stage=='SCHEDULED'
        await auto.publish_item(s,flow,item)
        assert await s.scalar(select(func.count()).select_from(Post))==1
