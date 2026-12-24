"""Owner-scoped inspection must never approve, search, download or spend budget."""
from copy import deepcopy
from uuid import uuid4
from sqlalchemy import select,func
import pytest
from app.db.base import SessionMaker
from app.db.models import CreativeCandidate,MediaAsset,User
from app.db.auto_creative_models import CreativeFlow,FlowItem,CreativeSearchRun,VideoSuitabilityAnalysis
from app.db.resource_models import AutoCreativeProductionOperation as Operation,OperationResourceBudget as Budget,ResourceUsageEvent
from app.schemas.creative_search import SearchBrief
from app.services.creative_search import brief_hash
from app.services.storage import storage
from app.core.security import create_access_token
from test_resource_control import operation


async def fixture(client):
    ident=await operation(client)
    async with SessionMaker() as s:
        op=await s.get(Operation,ident)
        brief=SearchBrief(topic_description='Neutral nature scenes')
        candidates=[];items=[]
        for n in range(3):
            c=CreativeCandidate(user_id=op.user_id,provider='youtube',provider_reference_id=f'video-ref-{n}',
                url=f'https://www.youtube.com/watch?v=fixture-{n}',title=f'Nature clip {n}',duration_seconds=25,views=1200)
            s.add(c);await s.flush();candidates.append(c)
            item=FlowItem(creative_flow_id=op.flow_id,candidate_id=c.id,kind='IDEA',stage='REJECTED',dedup_key=str(n),
                data_json={'productionOperationId':str(op.id) if n<2 else str(uuid4()),'selectionReasons':['Не подходит язык']})
            s.add(item);await s.flush();items.append(item)
        asset=MediaAsset(user_id=op.user_id,type='video',source_path='fixtures/rejected-input.mp4',filename='saved-input.mp4',
            mime_type='video/mp4',size_bytes=18,duration_ms=25000,status='ready',metadata_json={'quarantine':True})
        s.add(asset);await s.flush()
        path=storage.path(asset.source_path);path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'saved-video-source')
        s.add(VideoSuitabilityAnalysis(creative_flow_id=op.flow_id,candidate_id=candidates[0].id,asset_id=asset.id,
            brief_hash=brief_hash(brief),brief_json=brief.model_dump(mode='json'),status='REJECT',
            result_json={'reasons':['В видео найден чужой баннер']}))
        s.add(CreativeSearchRun(creative_flow_id=op.flow_id,status='PARTIAL',brief_json=brief.model_dump(mode='json'),
            result_json={'productionOperationId':str(op.id),'candidateIds':[str(c.id) for c in candidates[:2]]}))
        op.metadata_json={'seenProviderIds':[c.provider_reference_id for c in candidates]}
        await s.commit()
        return ident,op.flow_id,[c.id for c in candidates],asset.id


async def test_list_includes_rejected_and_previous_candidates_and_preserves_every_guard(auth_client):
    ident,flow,ids,asset=await fixture(auth_client)
    async with SessionMaker() as s:
        budgets=list(await s.scalars(select(Budget).where(Budget.operation_id==ident)))
        before=deepcopy([(b.limits_json,b.used_json) for b in budgets])
    response=await auth_client.get(f'/auto-creatives/operations/{ident}/candidates')
    assert response.status_code==200
    result=response.json();assert result['total']==3
    rows={r['id']:r for r in result['items']}
    assert rows[str(ids[0])]['status']=='REJECT' and rows[str(ids[0])]['fileAvailable']
    assert rows[str(ids[0])]['reasons']==['В видео найден чужой баннер']
    assert rows[str(ids[1])]['status']=='FILTERED'
    assert rows[str(ids[2])]['fromPreviousRun']
    async with SessionMaker() as s:
        budgets=list(await s.scalars(select(Budget).where(Budget.operation_id==ident)))
        assert before==[(b.limits_json,b.used_json) for b in budgets]
        assert (await s.get(MediaAsset,asset)).metadata_json['quarantine']
        assert (await s.scalar(select(VideoSuitabilityAnalysis))).status=='REJECT'
        assert await s.scalar(select(func.count()).select_from(ResourceUsageEvent))==0


async def test_owner_can_inspect_rejected_file_without_admitting_it_to_studio(auth_client):
    ident,flow,ids,asset=await fixture(auth_client)
    response=await auth_client.get(f'/auto-creatives/operations/{ident}/candidates/{ids[0]}/file')
    assert response.status_code==200 and response.content==b'saved-video-source'
    assert response.headers['cache-control']=='private, no-store'
    blocked=await auth_client.get(f'/studio/assets/{asset}/file')
    assert blocked.status_code in {400,422} and 'VIDEO_GATE_REQUIRED' in blocked.text
    async with SessionMaker() as s:
        assert (await s.get(MediaAsset,asset)).metadata_json['quarantine']
        assert (await s.scalar(select(VideoSuitabilityAnalysis))).status=='REJECT'


async def test_other_owner_cannot_list_or_guess_file(auth_client):
    ident,flow,ids,asset=await fixture(auth_client)
    async with SessionMaker() as s:
        other=User(email='candidate-other@example.test',password_hash='unused')
        s.add(other);await s.commit();token=create_access_token(other.id)
    headers={'Authorization':'Bearer '+token}
    for path in [f'/auto-creatives/operations/{ident}/candidates',
        f'/auto-creatives/operations/{ident}/candidates/{ids[0]}/file']:
        assert (await auth_client.get(path,headers=headers)).status_code==404


async def test_missing_file_and_unrelated_candidate_return_404_without_work(auth_client):
    ident,flow,ids,asset=await fixture(auth_client)
    storage.path('fixtures/rejected-input.mp4').unlink()
    response=await auth_client.get(f'/auto-creatives/operations/{ident}/candidates/{ids[0]}/file')
    assert response.status_code==404
    assert (await auth_client.get(f'/auto-creatives/operations/{ident}/candidates/{uuid4()}/file')).status_code==404
    rows=(await auth_client.get(f'/auto-creatives/operations/{ident}/candidates')).json()['items']
    assert not next(r for r in rows if r['id']==str(ids[0]))['fileAvailable']


async def test_pagination_and_saved_run_membership_survive_later_item_updates(auth_client):
    ident,flow,ids,asset=await fixture(auth_client)
    async with SessionMaker() as s:
        op=await s.get(Operation,ident);op.metadata_json={}
        for item in await s.scalars(select(FlowItem).where(FlowItem.creative_flow_id==flow)):
            item.data_json={'productionOperationId':str(uuid4())}
        await s.commit()
    one=(await auth_client.get(f'/auto-creatives/operations/{ident}/candidates?limit=1')).json()
    two=(await auth_client.get(f'/auto-creatives/operations/{ident}/candidates?limit=1&offset=1')).json()
    assert one['total']==2 and one['items'][0]['id']!=two['items'][0]['id']
    assert (await auth_client.get(f'/auto-creatives/operations/{ident}/candidates?limit=51')).status_code==422


async def test_foreign_candidate_is_not_exposed_even_if_linked_to_owned_flow(auth_client):
    ident,flow,ids,asset=await fixture(auth_client)
    async with SessionMaker() as s:
        other=User(email='foreign-candidate@example.test',password_hash='unused');s.add(other);await s.flush()
        c=CreativeCandidate(user_id=other.id,provider='youtube',provider_reference_id='private',url='https://example.test',title='Private candidate')
        s.add(c);await s.flush()
        s.add(FlowItem(creative_flow_id=flow,candidate_id=c.id,dedup_key='foreign',data_json={'productionOperationId':str(ident)}))
        await s.commit();foreign=c.id
    rows=(await auth_client.get(f'/auto-creatives/operations/{ident}/candidates')).json()['items']
    assert len(rows)==3 and str(foreign) not in {r['id'] for r in rows}

