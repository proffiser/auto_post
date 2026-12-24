"""A selected candidate must enter the existing source/render pipeline on flow activation."""
from uuid import UUID,uuid4
from copy import deepcopy
from unittest.mock import AsyncMock
import pytest
from sqlalchemy import select,func
from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import CreativeCandidate,StudioProject,Post,utcnow
from app.db.auto_creative_models import CreativeFlow,FlowItem,CreativeFlowJob,DownloadSourceJob,VideoSuitabilityAnalysis
from app.services.studio_workflow_contract import read_workflow
from app.services.creative_search import brief_for,brief_hash
from test_studio_channel_profile import confirmed

async def selected(client,monkeypatch,rights='UNKNOWN',confirmed_rights=True,busy=False):
    data,url,state=await confirmed(client,monkeypatch)
    monkeypatch.setattr(settings,'creative_text_api_key','synthetic-fixture-key')
    async with SessionMaker() as s:
        candidate=CreativeCandidate(user_id=data['owner'],provider='youtube',provider_reference_id=uuid4().hex[:11],
            url='https://www.youtube.com/watch?v=abcdefghijk',title='Selected fixture source',metadata_json={'rightsStatus':rights})
        s.add(candidate);await s.flush()
        item=FlowItem(creative_flow_id=data['flow'],candidate_id=candidate.id,kind='IDEA',stage='IDEAS',
            dedup_key='reference:'+str(candidate.id),data_json={})
        s.add(item)
        for iid in data['items']:(await s.get(FlowItem,iid)).preview_output_id=None
        project=await s.get(StudioProject,data['project']);wf=read_workflow(project).model_dump(mode='json',by_alias=True)
        wf.update(candidateIds=[str(candidate.id)],rightsConfirmed=confirmed_rights,currentStep='PUBLISHING')
        project.settings_json={**project.settings_json,'workflow':wf}
        if busy:s.add(CreativeFlowJob(creative_flow_id=data['flow'],stage='PERFORMANCE_COLLECTION',key='running-fixture',status='RUNNING'))
        await s.commit();data.update(candidate=candidate.id,idea=item.id)
    return data,url

async def test_selected_launch_queues_montage_without_old_previews_and_is_idempotent(auth_client,monkeypatch):
    data,url=await selected(auth_client,monkeypatch)
    first=await auth_client.post(url+'/activate',json={'mode':'ASSISTED'})
    assert first.status_code==200,first.text
    result=first.json();assert result['active'] and result['trialOnly'] and result['initialCandidateId']==str(data['candidate'])
    again=await auth_client.post(url+'/activate',json={'mode':'ASSISTED'})
    assert again.status_code==200 and again.json()['initialOperationId']==result['initialOperationId'],again.text
    async with SessionMaker() as s:
        op=await s.get(DownloadSourceJob,UUID(result['initialOperationId']))
        assert op.candidate_id==data['candidate'] and op.item_id==data['idea'] and op.status=='QUEUED'
        assert await s.scalar(select(func.count()).select_from(CreativeFlowJob).where(CreativeFlowJob.stage=='SOURCE_DOWNLOAD'))==1
        assert await s.scalar(select(func.count()).select_from(CreativeFlowJob).where(CreativeFlowJob.stage=='DISCOVERY'))==0
        assert (await s.get(CreativeCandidate,data['candidate'])).metadata_json['rightsStatus']=='USER_CONFIRMED'
        assert (await s.get(CreativeFlow,data['flow'])).next_run_at.replace(tzinfo=utcnow().tzinfo)>utcnow()
        assert await s.scalar(select(func.count()).select_from(Post))==0

@pytest.mark.parametrize('rights,confirmed_rights,code',[('BLOCKED',True,'SOURCE_RIGHTS_BLOCKED'),('UNKNOWN',False,'RIGHTS_CONFIRMATION_REQUIRED')])
async def test_selected_launch_preserves_rights_and_rolls_back_activation(auth_client,monkeypatch,rights,confirmed_rights,code):
    data,url=await selected(auth_client,monkeypatch,rights,confirmed_rights)
    response=await auth_client.post(url+'/activate',json={'mode':'ASSISTED'})
    assert response.status_code==422 and response.json()['code']==code,response.text
    async with SessionMaker() as s:
        assert not (await s.get(StudioProject,data['project'])).settings_json['channelSetup']['active']
        assert await s.scalar(select(func.count()).select_from(DownloadSourceJob))==0

async def test_existing_unrelated_job_does_not_discard_selected_launch(auth_client,monkeypatch):
    data,url=await selected(auth_client,monkeypatch,busy=True)
    response=await auth_client.post(url+'/activate',json={'mode':'ASSISTED'})
    assert response.status_code==200 and response.json()['initialOperationId'],response.text
    async with SessionMaker() as s:
        job=await s.scalar(select(CreativeFlowJob).where(CreativeFlowJob.key=='running-fixture'))
        assert job.status=='RUNNING'

async def test_first_explicit_creation_can_retry_failed_acquisition_once(auth_client,monkeypatch):
    from app.services import auto_creative_search
    data,url=await selected(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);brief=brief_for(flow)
        s.add(VideoSuitabilityAnalysis(creative_flow_id=flow.id,candidate_id=data['candidate'],brief_hash=brief_hash(brief),
            brief_json=brief.model_dump(mode='json'),status='FAILED',error_code='YOUTUBE_DOWNLOAD_FAILED'))
        await s.commit()
    retry=AsyncMock();monkeypatch.setattr(auto_creative_search,'request_video_check',retry)
    a=await auth_client.post(url+'/activate',json={});b=await auth_client.post(url+'/activate',json={})
    assert a.status_code==b.status_code==200,(a.text,b.text)
    assert retry.await_count==1 and retry.call_args.kwargs['retry'] is True

async def test_wizard_step_can_save_during_job_but_configuration_cannot(auth_client,monkeypatch):
    data,url=await selected(auth_client,monkeypatch,busy=True)
    async with SessionMaker() as s:workflow=read_workflow(await s.get(StudioProject,data['project'])).model_dump(mode='json',by_alias=True)
    workflow['currentStep']='VARIANTS'
    response=await auth_client.patch(f"/studio/projects/{data['project']}/workflow",json=workflow)
    assert response.status_code==200,response.text
    changed=deepcopy(workflow);changed['variantSettings']['variants']=10
    response=await auth_client.patch(f"/studio/projects/{data['project']}/workflow",json=changed)
    assert response.status_code==409 and response.json()['code']=='WORKFLOW_BUSY',response.text

async def test_selected_candidate_does_not_enable_auto_without_existing_acceptance(auth_client,monkeypatch):
    data,url=await selected(auth_client,monkeypatch)
    response=await auth_client.post(url+'/activate',json={'mode':'AUTO'})
    assert response.status_code==422 and response.json()['code']=='CHANNEL_TRIAL_REVIEW_REQUIRED',response.text
