"""An uncertain overlay retries the same preview through the ordinary job path."""
from copy import deepcopy
from unittest.mock import AsyncMock
from sqlalchemy import select,func
from app.db.base import SessionMaker
from app.db.models import StudioOutput,StudioMediaJob,CreativeVariant
from app.db.auto_creative_models import CreativeFlow,FlowItem,CreativeFlowJob
from app.services.storage import storage
from app.services import auto_creatives
from app.services.autopilot_config import state
from test_autopilot_actions import reviewed_fixture


async def uncertain_preview(client,monkeypatch):
    data=await reviewed_fixture(client,monkeypatch)
    path=storage.path('fixtures/preview.mp4');path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'preview fixture')
    async with SessionMaker() as session:
        item=await session.get(FlowItem,data['item'])
        item.qa_json={'status':'WARNINGS','errors':[],'warnings':['Uncertain overlay'],
            'videoAnalysis':{'overlays':[{'type':'UNKNOWN_OVERLAY','text':'MI'}]}}
        await session.commit()
    return data


async def test_auto_fix_rechecks_same_preview_and_never_approves_or_creates_another_render(auth_client,monkeypatch):
    data=await uncertain_preview(auth_client,monkeypatch)
    async with SessionMaker() as session:
        from app.services.autopilot_exceptions import report
        flow=await session.get(CreativeFlow,data['flow']);item=await session.get(FlowItem,data['item'])
        await report(session,flow,'PREVIEW_QA_FAILED','Old failed check',item=item,category='QA')
        await report(session,flow,'ACCOUNT_NOT_READY','Another issue',item=item,category='PUBLICATION')
        await session.commit()
        variant_count=await session.scalar(select(func.count()).select_from(CreativeVariant))
        output_count=await session.scalar(select(func.count()).select_from(StudioOutput))
    payload={'itemIds':[str(data['item'])],'action':'auto-fix'}
    for _ in range(2):
        response=await auth_client.post('/auto-creatives/items/bulk-action',json=payload)
        assert response.status_code==200 and response.json()['items'][0]['ok'],response.text
    monkeypatch.setattr(auto_creatives,'qa_output',AsyncMock(return_value={'status':'PASSED','errors':[],'warnings':[]}))
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,data['flow']);item=await session.get(FlowItem,data['item'])
        assert item.stage=='CREATING' and item.preview_output_id==data['preview'] and item.approved_at is None
        assert item.data_json['autopilotQaRecheck']['attempt']==1
        jobs=list(await session.scalars(select(CreativeFlowJob).where(CreativeFlowJob.entity_id==item.id,
            CreativeFlowJob.stage=='ADVANCE')))
        assert len(jobs)==1
        await auto_creatives.advance_item(auto_creatives.AtomicSession(session),flow,item)
        assert item.stage=='REVIEW' and item.qa_json['status']=='PASSED' and item.approved_at is None
        assert state(flow).get('calibrationCompleted',0)==0
        from app.services.autopilot_exceptions import list_open
        assert {e.error_code for e in await list_open(session,flow)}=={'ACCOUNT_NOT_READY'}
        assert await session.scalar(select(func.count()).select_from(StudioOutput))==output_count
        assert await session.scalar(select(func.count()).select_from(CreativeVariant))==variant_count


async def test_changed_render_is_not_rechecked_as_if_it_were_current(auth_client,monkeypatch):
    data=await uncertain_preview(auth_client,monkeypatch)
    async with SessionMaker() as session:
        output=await session.get(StudioOutput,data['preview']);metadata=deepcopy(output.metadata_json)
        metadata['creative']['ctaText']='Different render settings';output.metadata_json=metadata;await session.commit()
    response=await auth_client.post('/auto-creatives/items/bulk-action',json={'itemIds':[str(data['item'])],'action':'auto-fix'})
    assert response.status_code==200 and not response.json()['items'][0]['ok']
    async with SessionMaker() as session:
        item=await session.get(FlowItem,data['item']);assert item.stage=='REVIEW' and not item.approved_at
        assert not item.data_json.get('autopilotQaRecheck')


async def test_gameplay_type_conflict_rechecks_the_existing_file_without_a_new_render(auth_client,monkeypatch):
    data=await uncertain_preview(auth_client,monkeypatch)
    async with SessionMaker() as session:
        item=await session.get(FlowItem,data['item']);job=await session.get(StudioMediaJob,data['job'])
        item.stage='NEEDS_ATTENTION';item.qa_json={'status':'FAILED','errors':['Вместо игрового процесса в исходнике снято реальное событие'],
            'videoAnalysis':{'media_kind':'LIVE_ACTION','content_type':'SPORTS_ACTION'}}
        job.payload_json={**job.payload_json,'autopilot':{'sourceGate':{'content_type':'GAMEPLAY','media_kind':'GAMEPLAY',
            'video_analyzed':True,'sampling_complete':True,'checksum':'verified-source'}}}
        await session.commit()
    response=await auth_client.post('/auto-creatives/items/bulk-action',json={'itemIds':[str(data['item'])],'action':'auto-fix'})
    assert response.status_code==200 and response.json()['items'][0]['ok'],response.text
    async with SessionMaker() as session:
        item=await session.get(FlowItem,data['item'])
        assert item.stage=='CREATING' and item.preview_output_id==data['preview'] and not item.approved_at
        assert item.data_json['autopilotQaRecheck']['attempt']==1
        jobs=list(await session.scalars(select(CreativeFlowJob).where(CreativeFlowJob.entity_id==item.id)))
        assert len(jobs)==1 and jobs[0].stage=='ADVANCE'


async def test_repeated_uncertainty_has_a_bounded_retry_and_never_resets_approval(auth_client,monkeypatch):
    data=await uncertain_preview(auth_client,monkeypatch)
    async with SessionMaker() as session:
        item=await session.get(FlowItem,data['item'])
        item.data_json={**item.data_json,'autopilotQaRecheck':{
            'renderHash':auto_creatives.render_identity(item.data_json['plan']),'attempt':2}}
        await session.commit()
    response=await auth_client.post('/auto-creatives/items/bulk-action',json={'itemIds':[str(data['item'])],'action':'auto-fix'})
    assert response.status_code==200 and not response.json()['items'][0]['ok']
    async with SessionMaker() as session:
        item=await session.get(FlowItem,data['item']);assert item.stage=='REVIEW' and item.approved_at is None
        assert await session.scalar(select(func.count()).select_from(CreativeFlowJob).where(CreativeFlowJob.entity_id==item.id))==0
