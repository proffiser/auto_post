"""Publication copy is an owned, grounded draft, never an implicit publish."""
import json
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, func
from app.db.base import SessionMaker
from app.db.models import StudioMediaJob, Post, MiningAuditEvent
from app.db.auto_creative_models import CreativeFlow, FlowItem
from app.services import studio_caption as caption
from app.services.creative_diversity import scene_catalog
from test_auto_creative_batch import fixture


async def setup(client, monkeypatch):
    data=await fixture(client,monkeypatch)
    async with SessionMaker() as s:
        item=await s.get(FlowItem,data['items'][0]);job=await s.get(StudioMediaJob,item.analysis_job_id)
        scenes=scene_catalog([],[],64)
        for scene in scenes:scene.update(summary='Машина едет по дороге на фоне заката',confidence=.95,classificationSource='ai')
        scenes.append({'scene_id':999,'start':100,'end':110,'summary':'EXCLUDED PRIVATE CONTENT','confidence':.99})
        words=[{'start':i+.1,'end':i+.3,'word':'дорога'} for i in range(64)]
        job.result_json={**job.result_json,'scenes':scenes,'sourceWords':words};await s.commit()
        return data,f'/studio/projects/{item.project_id}/variants/{item.id}/caption-draft',{'accountId':str(data['account']),'previewOutputId':item.preview_output_id}


def model_stub(monkeypatch, seen):
    async def generate(model,name,content,instructions,**kwargs):
        info=json.loads(content[0]['text']);seen.append(info)
        result=model(caption='Дорога навстречу закату. Какой красивый вечер! #закат',evidence_scene_ids=[info['selected_scenes'][0]['scene_id']])
        kwargs['validate'](result)
        return result
    monkeypatch.setattr(caption,'ask_model',generate)


async def test_selected_content_draft_does_not_schedule_or_change_flow(auth_client,monkeypatch):
    data,url,request=await setup(auth_client,monkeypatch);seen=[];model_stub(monkeypatch,seen)
    async with SessionMaker() as s:
        before=deepcopy((await s.get(CreativeFlow,data['flow'])).settings_json)
        original=deepcopy((await s.get(FlowItem,data['items'][0])).data_json)
    response=await auth_client.post(url,json=request)
    assert response.status_code==200,response.text
    assert response.json()['previewOutputId']==request['previewOutputId']
    assert 'закату' in response.json()['caption']
    assert 'EXCLUDED PRIVATE CONTENT' not in json.dumps(seen,ensure_ascii=False)
    assert seen[0]['language']=='ru' and seen[0]['platform']=='tiktok'
    async with SessionMaker() as s:
        assert (await s.get(CreativeFlow,data['flow'])).settings_json==before
        assert (await s.get(FlowItem,data['items'][0])).data_json==original
        for iid in data['items']:assert (await s.get(FlowItem,iid)).stage=='REVIEW'
        assert await s.scalar(select(func.count()).select_from(Post))==0


@pytest.mark.parametrize('bad',['preview','account','qa','evidence'])
async def test_invalid_context_never_calls_ai(auth_client,monkeypatch,bad):
    from uuid import uuid4
    data,url,request=await setup(auth_client,monkeypatch);model=AsyncMock();monkeypatch.setattr(caption,'ask_model',model)
    if bad=='preview':request['previewOutputId']+=99999
    elif bad=='account':request['accountId']=str(uuid4())
    else:
        async with SessionMaker() as s:
            if bad=='qa':
                item=await s.get(FlowItem,data['items'][0]);item.qa_json={'status':'FAILED','errors':['bad file']}
            else:
                job=await s.get(StudioMediaJob,data['job']);job.result_json={**job.result_json,'scenes':[]}
            await s.commit()
    response=await auth_client.post(url,json=request)
    assert response.status_code in {404,409,422},response.text
    model.assert_not_awaited()


async def test_ai_failure_is_actionable_without_fake_text(auth_client,monkeypatch):
    data,url,request=await setup(auth_client,monkeypatch)
    monkeypatch.setattr(caption,'ask_model',AsyncMock(side_effect=caption.SemanticAnalysisError('ИИ-сервис временно недоступен')))
    response=await auth_client.post(url,json=request)
    assert response.status_code==422 and response.json()['code']=='CAPTION_GENERATION_FAILED',response.text
    assert 'caption' not in response.json()


async def test_auto_variant_language_uses_workflow_language(auth_client,monkeypatch):
    data,url,request=await setup(auth_client,monkeypatch);seen=[];model_stub(monkeypatch,seen)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);flow.settings_json={**flow.settings_json,'language':'en'};await s.commit()
    response=await auth_client.post(url,json=request)
    assert response.status_code==200,response.text
    assert seen[0]['language']=='en'


async def test_rejection_while_ai_runs_discards_response(auth_client,monkeypatch):
    data,url,request=await setup(auth_client,monkeypatch)
    async def rejected(model,*args,**kwargs):
        async with SessionMaker() as s:
            item=await s.get(FlowItem,data['items'][0]);item.stage='REJECTED';await s.commit()
        return model(caption='Солнечная дорога у моря',evidence_scene_ids=[1])
    monkeypatch.setattr(caption,'ask_model',rejected)
    response=await auth_client.post(url,json=request)
    assert response.status_code==409 and response.json()['code']=='CREATIVE_PREVIEW_STALE',response.text


@pytest.mark.parametrize('text',['https://spam.example.com', '@foreign_account', '#a #b #c #d'])
async def test_existing_model_repair_rejects_unsafe_draft(auth_client,monkeypatch,text):
    from app.core.config import settings
    from app.services import creative_search
    data,url,request=await setup(auth_client,monkeypatch)
    monkeypatch.setattr(settings,'creative_text_api_key','synthetic-test-key')
    # Use the real schema validation / one-repair logic; network and budget are fixtures.
    claim=AsyncMock();monkeypatch.setattr(creative_search,'claim_ai_call',claim)
    async def response(*args,**kwargs):
        return {'caption':'Описание ролика '+text,'evidence_scene_ids':[1]}
    monkeypatch.setattr(creative_search,'_response',response)
    result=await auth_client.post(url,json=request)
    assert result.status_code==422 and result.json()['code']=='CAPTION_GENERATION_FAILED',result.text
    assert claim.await_count==2


def test_partial_visual_scene_cannot_describe_the_unseen_ending():
    from types import SimpleNamespace
    from app.core.errors import Invalid
    job=SimpleNamespace(asset_id='source',result_json={'scenes':[{'scene_id':1,'start':0,'end':10,
        'classificationSource':'ai','confidence':.95,'summary':'A win happens at the end'}]})
    plan={'assetId':'source','segments':[{'sceneId':1,'start':0,'end':2}]}
    with pytest.raises(Invalid):caption.selected_evidence(job,plan)
    plan['segments'][0]['end']=10
    assert caption.selected_evidence(job,plan)[0]['observed_content']=='A win happens at the end'


def test_merged_span_keeps_each_scenes_speech_separate():
    from types import SimpleNamespace
    job=SimpleNamespace(asset_id='source',result_json={'scenes':[{'scene_id':1,'start':0,'end':2},{'scene_id':2,'start':2,'end':4}],
        'sourceWords':[{'word':'first','start':.1,'end':.3},{'word':'second','start':2.1,'end':2.3},{'word':'excluded','start':5,'end':6}]})
    plan={'assetId':'source','segments':[{'sceneId':1,'sceneIds':[1,2],'start':0,'end':4}]}
    result=caption.selected_evidence(job,plan)
    assert [r['spoken_text'] for r in result]==['first','second']


def test_another_source_cannot_supply_caption_evidence():
    from types import SimpleNamespace
    from app.core.errors import Invalid
    job=SimpleNamespace(asset_id='source',result_json={'scenes':[{'scene_id':1,'start':0,'end':10,
        'classificationSource':'ai','confidence':.95,'summary':'Scene from another source'}]})
    plan={'assetId':'foreign','segments':[{'sceneId':1,'start':0,'end':10}]}
    with pytest.raises(Invalid):caption.selected_evidence(job,plan)
