"""Finite topic experiments without accounts, publication intent or repeated analysis."""
from uuid import UUID,uuid4
from types import SimpleNamespace
from unittest.mock import AsyncMock,Mock
from datetime import datetime,UTC
import pytest
from sqlalchemy import select,func
from app.core.config import settings
from app.core.errors import Invalid
from app.db.models import User,StudioProject,StudioOutput,Post,utcnow
from app.db.auto_creative_models import CreativeFlow,FlowItem,CreativeFlowJob
from app.db.autopilot_models import ContentCampaign,AutoCreativePlacement
from app.db.base import SessionMaker
from app.schemas.autopilot import PublishSettings,AutopilotInput
from app.services.autopilot_config import configuration,state,update_state,strategy_hash
from app.services.autopilot_views import buffer_state,overview
from app.services.autopilot_orchestrator import creation_need


async def setup_preview(client,monkeypatch):
    monkeypatch.setattr(settings,'auto_creatives_v2_enabled',True)
    monkeypatch.setattr(settings,'auto_creatives_v2_publishing_enabled',True)
    value={'name':'Горы и прогулки','strategy':{'topicDescription':'Спокойные прогулки в горах без разговоров','sourcePolicy':'OPEN_LICENSES'},
        'publishing':{'mode':'PREVIEW_ONLY','previewCount':3},'approvalMode':'AUTO','variantsPerIdea':1}
    result=await client.post('/auto-creatives/flows',json=value)
    assert result.status_code==201,result.text
    async with SessionMaker() as s:
        f=await s.get(CreativeFlow,UUID(result.json()['id']))
        update_state(f,confirmedStrategyHash=strategy_hash(configuration(f)));await s.commit()
    return value,result.json()


async def add_preview(s,f,index,*,stage='REVIEW',qa='WARNINGS',output_status='ready',legacy=False):
    project=StudioProject(user_id=f.user_id,name='Fixture preview');s.add(project);await s.flush()
    o=StudioOutput(project_id=project.id,variant_number=1,kind='preview',status=output_status,output_path='fixtures/preview.mp4')
    s.add(o);await s.flush()
    from app.services.storage import storage
    path=storage.path(o.output_path);path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'fixture')
    item=FlowItem(creative_flow_id=f.id,kind='VARIANT',dedup_key='preview-fixture:'+str(index),stage=stage,title='Fixture',
        project_id=project.id,preview_output_id=o.id,data_json={'autopilotLegacy':legacy},
        qa_json={'status':qa,'errors':['Rejected'] if qa=='FAILED' else [],'warnings':['Нужна оценка'] if qa=='WARNINGS' else []})
    s.add(item);await s.flush();return item


def test_legacy_defaults_and_preview_only_ignores_publication_selection():
    assert PublishSettings().mode=='PUBLISH'
    p=PublishSettings(mode='PREVIEW_ONLY',preview_count=3,account_ids=[uuid4()],account_group_ids=['other'],saved_view_ids=[uuid4()],posts_per_day=20)
    assert not p.account_ids and not p.account_group_ids and not p.saved_view_ids


async def test_new_topic_without_campaign_or_accounts_starts_when_publishing_is_enabled(auth_client,monkeypatch):
    from app.services import autopilot_accounts
    fetch=AsyncMock(side_effect=AssertionError('Preview must not touch devices'))
    monkeypatch.setattr(autopilot_accounts,'refresh_selected_devices',fetch)
    _,data=await setup_preview(auth_client,monkeypatch)
    assert data['configuration']['campaignId'] and not data['accounts']
    assert data['buffer']['requiredCount']==3 and data['buffer']['missingCount']==3
    result=await auth_client.post(f"/auto-creatives/flows/{data['id']}/start")
    assert result.status_code==200,result.text
    async with SessionMaker() as s:
        f=await s.get(CreativeFlow,UUID(data['id']));assert f.status=='ACTIVE' and state(f)['trialOnly']
        assert await creation_need(s,f)==3
        assert await s.scalar(select(func.count()).select_from(Post))==0
        assert await s.scalar(select(func.count()).select_from(AutoCreativePlacement))==0
    fetch.assert_not_awaited()


async def test_three_actual_warn_previews_fill_the_batch_without_operator_approval(auth_client,monkeypatch):
    from app.services.autopilot_optimization import require_deficit
    _,data=await setup_preview(auth_client,monkeypatch)
    async with SessionMaker() as s:
        f=await s.get(CreativeFlow,UUID(data['id']));f.status='ACTIVE'
        for n in range(3):await add_preview(s,f,n)
        b=await buffer_state(s,f);assert b['requiredCount']==3 and b['readyCount']==3 and b['missingCount']==0
        assert await creation_need(s,f)==0
        v=await overview(s,f);assert v['status']=='PREVIEWS_READY' and v['healthStatus']=='HEALTHY' and 'Публикация отключена' in v['healthMessage']
        with pytest.raises(Invalid) as caught:await require_deficit(s,f)
        assert caught.value.code=='CONTENT_BUFFER_FULL'
        assert not await s.scalar(select(func.count()).select_from(Post))


async def test_old_failed_and_unfinished_outputs_do_not_fill_the_preview_target(auth_client,monkeypatch):
    _,data=await setup_preview(auth_client,monkeypatch)
    async with SessionMaker() as s:
        f=await s.get(CreativeFlow,UUID(data['id']))
        await add_preview(s,f,1,legacy=True);await add_preview(s,f,2,qa='FAILED');await add_preview(s,f,3,output_status='queued')
        await add_preview(s,f,4,stage='CREATING',output_status='processing')
        b=await buffer_state(s,f);assert b['readyCount']==0 and b['inProgressCount']==1 and b['missingCount']==2


async def test_reserved_render_capacity_is_not_reported_as_finished_previews(auth_client,monkeypatch):
    _,data=await setup_preview(auth_client,monkeypatch)
    async with SessionMaker() as s:
        f=await s.get(CreativeFlow,UUID(data['id']));f.status='ACTIVE'
        for n in range(3):await add_preview(s,f,n,stage='CREATING',output_status='processing')
        b=await buffer_state(s,f)
        assert b['missingCount']==0 and b['inProgressCount']==3 and b['readyCount']==0
        v=await overview(s,f)
        assert v['status']=='ACTIVE' and v['metrics']['creating']==3 and '0 из 3' in v['healthMessage']


async def test_every_existing_action_refuses_publication_and_full_render(auth_client,monkeypatch):
    from app.services import autopilot_actions as actions,auto_creatives as auto
    from app.services.autopilot_schedule import reserve,plan_slots
    _,data=await setup_preview(auth_client,monkeypatch)
    async with SessionMaker() as s:
        f=await s.get(CreativeFlow,UUID(data['id']))
        assert await reserve(s,f,[],[])==[]
        assert plan_slots(f.id,configuration(f).publishing,['account'],[],now=utcnow())==[]
        calls=[actions.review(s,f,None,1,True),actions.publish_placement(s,f,None),auto.publish_item(s,f,None),
            auto.advance_item(s,f,SimpleNamespace(data_json={},kind='VARIANT',stage='FULL_RENDER'))]
        for call in calls:
            with pytest.raises(Invalid) as caught:await call
            assert caught.value.code=='PREVIEW_ONLY'


async def test_legacy_schedule_guard_cannot_bypass_preview_mode(auth_client,monkeypatch):
    from app.services import auto_creatives as auto
    _,data=await setup_preview(auth_client,monkeypatch)
    async with SessionMaker() as s:
        f=await s.get(CreativeFlow,UUID(data['id']))
        item=SimpleNamespace(approved_at=utcnow(),qa_json={'reviewChecks':list(auto.REVIEW_CHECKS)},creative_flow_id=f.id)
        fake=SimpleNamespace(scalar=AsyncMock(side_effect=[SimpleNamespace(project_id=uuid4(),id=1),uuid4(),item]),get=AsyncMock(return_value=f))
        with pytest.raises(Invalid) as caught:await auto.require_flow_approval(fake,SimpleNamespace(id=1,user_id=f.user_id,structure_json={'creativeFlowId':str(f.id)}))
        assert caught.value.code=='PREVIEW_ONLY'


async def test_changing_topic_preserves_previews_and_cancels_stale_queued_work(auth_client,monkeypatch):
    value,data=await setup_preview(auth_client,monkeypatch)
    async with SessionMaker() as s:
        f=await s.get(CreativeFlow,UUID(data['id']));i=await add_preview(s,f,1)
        job=CreativeFlowJob(creative_flow_id=f.id,entity_id=i.id,stage='ADVANCE',status='QUEUED',key='old-topic-work');s.add(job)
        await s.commit();iid=i.id;oid=i.preview_output_id;jid=job.id
    value['strategy']['topicDescription']='Короткие прогулки по городу без разговоров'
    response=await auth_client.patch(f"/auto-creatives/flows/{data['id']}",json=value)
    assert response.status_code==200,response.text
    assert not response.json()['strategyState']['confirmed']
    async with SessionMaker() as s:
        i=await s.get(FlowItem,iid);job=await s.get(CreativeFlowJob,jid)
        assert i.data_json['autopilotLegacy'] and i.preview_output_id==oid
        assert (await s.get(StudioOutput,oid)).status.value=='ready'
        assert job.status=='CANCELLED' and job.error_code=='TOPIC_CONFIGURATION_CHANGED'
        assert await s.scalar(select(func.count()).select_from(ContentCampaign))==1


async def test_extending_preview_target_reuses_confirmation_and_existing_results(auth_client,monkeypatch):
    value,data=await setup_preview(auth_client,monkeypatch)
    async with SessionMaker() as s:
        f=await s.get(CreativeFlow,UUID(data['id']));i=await add_preview(s,f,1);await s.commit();iid=i.id
    value['publishing']['previewCount']=5
    response=await auth_client.patch(f"/auto-creatives/flows/{data['id']}",json=value)
    assert response.status_code==200,response.text
    assert response.json()['strategyState']['confirmed'] and response.json()['buffer']['missingCount']==4
    async with SessionMaker() as s:assert not (await s.get(FlowItem,iid)).data_json.get('autopilotLegacy')


async def test_enabling_publication_retains_existing_previews_but_still_requires_accounts(auth_client,monkeypatch):
    value,data=await setup_preview(auth_client,monkeypatch)
    async with SessionMaker() as s:
        f=await s.get(CreativeFlow,UUID(data['id']));i=await add_preview(s,f,1);await s.commit();iid=i.id
    value['campaignId']=data['configuration']['campaignId'];value['publishing']['mode']='PUBLISH';value['approvalMode']='CALIBRATION'
    response=await auth_client.patch(f"/auto-creatives/flows/{data['id']}",json=value)
    assert response.status_code==200,response.text
    assert response.json()['strategyState']['confirmed']
    async with SessionMaker() as s:
        i=await s.get(FlowItem,iid);assert not i.data_json.get('autopilotLegacy') and i.stage=='REVIEW'
        assert await s.scalar(select(func.count()).select_from(Post))==0
    result=await auth_client.post(f"/auto-creatives/flows/{data['id']}/start")
    assert result.status_code==422 and result.json()['code']=='ACCOUNTS_REQUIRED'


async def test_ready_source_cannot_add_more_variants_than_the_remaining_preview_capacity(auth_client,monkeypatch):
    from app.services.auto_creatives import advance_item
    _,data=await setup_preview(auth_client,monkeypatch)
    async with SessionMaker() as s:
        f=await s.get(CreativeFlow,UUID(data['id']))
        existing=[await add_preview(s,f,1),await add_preview(s,f,2,stage='CREATING')]
        job=SimpleNamespace(status='ready',id=uuid4(),result_json={'plans':[{'variantId':str(uuid4()),'index':n} for n in range(6)]})
        db=SimpleNamespace(get=AsyncMock(return_value=job),scalars=AsyncMock(return_value=existing),scalar=AsyncMock(return_value=None),add=Mock(),commit=AsyncMock())
        parent=SimpleNamespace(kind='IDEA',stage='CREATING',analysis_job_id=job.id,data_json={},candidate_id=None,source_id=None,project_id=existing[0].project_id,id=uuid4())
        await advance_item(db,f,parent)
        assert db.add.call_count==1 and db.add.call_args.args[0].kind=='VARIANT'
        assert parent.stage=='SELECTED'


async def test_reconciliation_of_pass_previews_never_auto_approves_or_plans_posts(auth_client,monkeypatch):
    from app.services import autopilot_accounts,autopilot_actions,autopilot_correction
    from app.services.autopilot_orchestrator import reconcile
    fetch=AsyncMock(side_effect=AssertionError('Preview must not refresh phones'))
    approve=AsyncMock(side_effect=AssertionError('Preview must not approve full renders'))
    monkeypatch.setattr(autopilot_accounts,'refresh_selected_devices',fetch)
    monkeypatch.setattr(autopilot_actions,'auto_approve',approve)
    monkeypatch.setattr(autopilot_correction,'repair_preview',AsyncMock(return_value=False))
    _,data=await setup_preview(auth_client,monkeypatch)
    async with SessionMaker() as s:
        f=await s.get(CreativeFlow,UUID(data['id']));f.status='ACTIVE'
        for n in range(3):await add_preview(s,f,n,qa='PASSED')
        await reconcile(s,f,search=False)
        assert await s.scalar(select(func.count()).select_from(Post))==0
        assert await s.scalar(select(func.count()).select_from(AutoCreativePlacement))==0
        assert {i.stage for i in await s.scalars(select(FlowItem).where(FlowItem.creative_flow_id==f.id))}=={'REVIEW'}
    fetch.assert_not_awaited();approve.assert_not_awaited()
