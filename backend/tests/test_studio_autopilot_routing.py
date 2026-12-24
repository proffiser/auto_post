"""A mapped autopilot must never present the old raw search pool as ready content."""
from copy import deepcopy
from uuid import UUID,uuid4
from unittest.mock import AsyncMock
from sqlalchemy import select,func
from app.db.base import SessionMaker
from app.db.models import StudioProject
from app.db.auto_creative_models import CreativeFlow,FlowItem,CreativeFlowJob
from app.services import studio_workflow as service,tasks
from test_autopilot_contract import setup


async def mapped(client,monkeypatch):
    _,data=await setup(client,monkeypatch)
    response=await client.post(f'/studio/flows/{data["id"]}/project')
    assert response.status_code==200,response.text
    return UUID(data['id']),UUID(response.json()['projectId'])


async def test_mapped_autopilot_opens_canonical_screen_and_preserves_large_archive(auth_client,monkeypatch):
    flow_id,project_id=await mapped(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,flow_id);before=deepcopy(flow.settings_json)
        session.add_all([FlowItem(creative_flow_id=flow_id,kind='IDEA',stage='REJECTED',dedup_key=f'archive:{i}',
            title='Unrelated archived fixture',data_json={'configurationSuperseded':True}) for i in range(220)])
        session.add(FlowItem(creative_flow_id=flow_id,kind='VARIANT',stage='REVIEW',dedup_key='retained-preview',title='Existing preview'))
        await session.commit()
    enqueue=AsyncMock();monkeypatch.setattr(tasks,'enqueue',enqueue)
    response=await auth_client.get(f'/studio/projects/{project_id}/workflow')
    assert response.status_code==200,response.text
    result=response.json()
    assert result['autopilotFlowId']==str(flow_id)
    assert result['items']==[] and result['jobs']==[] and not result['legacy']
    async with SessionMaker() as session:
        assert await session.scalar(select(func.count()).select_from(FlowItem).where(FlowItem.creative_flow_id==flow_id))==221
        assert (await session.get(CreativeFlow,flow_id)).settings_json==before
    enqueue.assert_not_awaited()


async def test_old_workspace_mutations_cannot_overwrite_strategy_or_start_paid_work(auth_client,monkeypatch):
    flow_id,project_id=await mapped(auth_client,monkeypatch)
    current=(await auth_client.get(f'/studio/projects/{project_id}/workflow')).json()
    async with SessionMaker() as session:before=deepcopy((await session.get(CreativeFlow,flow_id)).settings_json)
    enqueue=AsyncMock();monkeypatch.setattr(tasks,'enqueue',enqueue)
    actions=[('PATCH','workflow',current['workflow']),('POST','sources/search',{}),
        ('POST','sources/url',{'url':'https://example.test/fixture.mp4','rightsConfirmed':True}),
        ('POST','variants/generate',{}),('POST',f'source-candidates/{uuid4()}/select',{'rightsConfirmed':True})]
    for method,suffix,payload in actions:
        result=await auth_client.request(method,f'/studio/projects/{project_id}/{suffix}',json=payload)
        assert result.status_code==409,(suffix,result.status_code,result.text)
        assert result.json()['code']=='AUTOPILOT_WORKSPACE_REQUIRED'
    async with SessionMaker() as session:
        assert (await session.get(CreativeFlow,flow_id)).settings_json==before
        assert not list(await session.scalars(select(CreativeFlowJob).where(CreativeFlowJob.creative_flow_id==flow_id)))
    enqueue.assert_not_awaited()


async def test_render_engine_project_is_not_mistaken_for_the_old_mapped_workspace(auth_client,monkeypatch):
    flow_id,_=await mapped(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,flow_id)
        engine=StudioProject(user_id=flow.user_id,name='Existing rendering project',settings_json={'creativeFlowId':str(flow_id)})
        session.add(engine);await session.flush()
        assert not service.autopilot_workspace(engine,flow)
        assert (await service.require_manual_workspace(session,engine)).id==flow_id


async def test_canonical_autopilot_hint_does_not_expose_foreign_projects(auth_client,client,monkeypatch):
    _,project_id=await mapped(auth_client,monkeypatch)
    await client.post('/auth/logout')
    registered=await client.post('/auth/register',json={'name':'Other','email':'other-routing@example.com','password':'Fixture123!'})
    assert registered.status_code==201,registered.text
    response=await client.get(f'/studio/projects/{project_id}/workflow')
    assert response.status_code==404
