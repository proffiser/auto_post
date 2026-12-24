"""Caption preferences change metadata without invalidating the approved edit."""
import copy
import hashlib
import json
from uuid import UUID
import pytest
from app.db.base import SessionMaker
from app.db.models import StudioOutput,Video
from app.db.auto_creative_models import CreativeFlow,FlowItem
from app.services.autopilot_config import state,update_state
from app.services.autopilot_actions import caption_key,final_caption,queue_final_caption,run_final_caption
from app.services.auto_creatives import render_identity,require_flow_approval
from app.services import creative_search
from test_autopilot_publishing import publication_fixture


def preferences(flow,**changes):
    value=copy.deepcopy(state(flow)['configuration'])
    value['publishing'].update(changes)
    update_state(flow,configuration=value)


async def test_default_caption_fingerprint_remains_compatible(auth_client,monkeypatch):
    data=await publication_fixture(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);item=await s.get(FlowItem,data['item'])
        cfg=state(flow)['configuration']
        expected={'render':render_identity(item.data_json['plan']),'output':item.output_id,
            'sourceAttribution':item.data_json['plan'].get('sourceAttribution',''),
            'campaign':state(flow)['campaignSnapshot'],'platforms':cfg['publishing']['platforms']}
        assert caption_key(flow,item)==hashlib.sha256(json.dumps(expected,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


async def test_credit_visibility_preserves_approval_and_never_readds_credit_at_send(auth_client,monkeypatch):
    data=await publication_fixture(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);item=await s.get(FlowItem,data['item'])
        plan={**item.data_json['plan'],'sourceAttribution':'Original author; original source URL; license'}
        item.data_json={**item.data_json,'plan':plan}
        before=caption_key(flow,item);review_hash=item.qa_json['reviewHash']
        assert final_caption(flow,item,'instagram').endswith(plan['sourceAttribution'])
        preferences(flow,includeSourceCredit=False)
        assert caption_key(flow,item)==before
        assert item.qa_json['reviewHash']==review_hash==render_identity(plan)
        assert final_caption(flow,item,'instagram')=='Final approved caption'
        output=await s.get(StudioOutput,item.output_id)
        video=await s.get(Video,output.video_id)
        assert await require_flow_approval(s,video)=={'sourceAttribution':''}
        assert item.data_json['plan']['sourceAttribution']==plan['sourceAttribution']


async def test_caption_language_and_style_invalidate_only_the_caption(auth_client,monkeypatch):
    data=await publication_fixture(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);item=await s.get(FlowItem,data['item'])
        old=caption_key(flow,item);plan=copy.deepcopy(item.data_json['plan']);approved=item.approved_at
        preferences(flow,captionLanguage='es',captionMode='COMMENT')
        assert caption_key(flow,item)!=old
        assert item.data_json['plan']==plan and item.approved_at==approved
        assert item.stage=='READY_TO_PUBLISH'


@pytest.mark.parametrize('language',['ru','es'])
async def test_final_comment_uses_selected_language_and_only_existing_final_evidence(auth_client,monkeypatch,language):
    data=await publication_fixture(auth_client,monkeypatch)
    calls=[]
    async def model(cls,name,content,instructions,**kwargs):
        payload=json.loads(content[0]['text'])
        assert name=='autopilot_final_caption' and payload['language']==language
        assert payload['caption_mode']=='COMMENT' and payload['selected_scenes']
        assert 'viewer reaction' in instructions and 'source credits' in instructions
        result=cls(caption='Красиво получилось!' if language=='ru' else '¡Qué bonito!',
            evidence_scene_ids=[payload['selected_scenes'][0]['scene_id']])
        kwargs['validate'](result);calls.append(payload);return result
    monkeypatch.setattr(creative_search,'ask_model',model)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);item=await s.get(FlowItem,data['item'])
        preferences(flow,autoDescription=True,caption='',captionLanguage=language,captionMode='COMMENT',includeSourceCredit=False)
        await queue_final_caption(s,flow,item)
        from app.db.auto_creative_models import CreativeFlowJob
        job=await s.get(CreativeFlowJob,UUID(item.data_json['publicationCaption']['jobId']))
        await run_final_caption(s,flow,item,job)
        assert len(calls)==1 and item.data_json['publicationCaption']['status']=='READY'
        assert final_caption(flow,item,'instagram')==('Красиво получилось!' if language=='ru' else '¡Qué bonito!')
