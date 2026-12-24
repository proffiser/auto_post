"""Product views explain failure while the job retains its original diagnostic."""
from uuid import UUID
from app.db.base import SessionMaker
from app.db.models import CreativeCandidate
from app.db.auto_creative_models import CreativeFlow,CreativeFlowJob,FlowItem
from app.services.autopilot_exceptions import report
from test_autopilot_contract import setup


async def test_story_budget_is_explained_without_exposing_planner_internals(auth_client,monkeypatch):
    _,data=await setup(auth_client,monkeypatch)
    technical='ИИ не смог подтвердить связную историю: Обязательное ядро занимает 74.6 с при бюджете 42.5 с'
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']))
        candidate=CreativeCandidate(user_id=flow.user_id,provider='youtube',provider_reference_id='failureview',
            url='https://www.youtube.com/watch?v=failureview',title='Source fixture')
        session.add(candidate);await session.flush()
        item=FlowItem(creative_flow_id=flow.id,kind='VARIANT',stage='NEEDS_ATTENTION',dedup_key='failed-story',
            error_message=technical,title='Source fixture',candidate_id=candidate.id)
        session.add(item);await session.flush()
        job=CreativeFlowJob(creative_flow_id=flow.id,entity_id=item.id,stage='VARIANT_PLANNING',key='failed-story-job',
            status='FAILED',error_code='PLANNING_FAILED',error_message=technical)
        session.add(job);await report(session,flow,'PLANNING_FAILED',technical,item=item,category='EDITING')
        await session.commit();jid=job.id
    content=await auth_client.get('/auto-creatives/flows/'+data['id']+'/content?status=review')
    exceptions=await auth_client.get('/auto-creatives/flows/'+data['id']+'/exceptions')
    assert content.status_code==exceptions.status_code==200
    assert content.json()['items'][0]['error']=='Из этого исходника не удалось собрать законченный ролик выбранной длительности.'
    assert content.json()['items'][0]['source']=='YouTube'
    assert '74.6' not in exceptions.text and 'Обязательное ядро' not in exceptions.text
    async with SessionMaker() as session:
        assert (await session.get(CreativeFlowJob,jid)).error_message==technical
