"""Channel decisions over existing flow jobs, renderer and Scheduler."""
import hashlib,json,uuid
from types import SimpleNamespace
from sqlalchemy import select
from app.core.errors import Invalid
from app.db.models import utcnow, MediaAsset, CreativeCandidate
from app.db.auto_creative_models import FlowItem, FlowSource
from app.services.studio_channel_profile import flow_project,current
from app.services.studio_workflow_contract import read_workflow


def caption_key(flow,item,account_id,profile_hash):
    from app.services.auto_creatives import render_identity,config
    cfg=config(flow)
    value={'identity':render_identity(item.data_json.get('plan',{})),'preview':item.preview_output_id,
           'account':str(account_id),'profile':profile_hash,'language':cfg.language,
           'forbidden':cfg.forbidden_claims,'responsible':cfg.responsible_text}
    return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()


async def queue_caption(session,flow,item,*,retry=False):
    from app.services import auto_creatives as auto
    project=await flow_project(session,flow)
    if not project:return None
    wf=read_workflow(project,flow);state=current(project,wf)
    if not state or not state['confirmed'] or not wf.publishing_settings.auto_description or wf.publishing_settings.caption.strip():return None
    if len(wf.publishing_settings.account_ids)!=1:return None
    if item.stage not in {'REVIEW','NEEDS_ATTENTION'} or item.qa_json.get('errors') or item.qa_json.get('status') not in {'WARNINGS','PASSED'}:return None
    account=wf.publishing_settings.account_ids[0];fingerprint=caption_key(flow,item,account,state['inputHash'])
    old=item.data_json.get('publicationCaption') or {}
    try:await auto.usable_source(session,flow,item)
    except Invalid as exc:
        record={'status':'NEEDS_SOURCE_CHECK','error':exc.detail,'fingerprint':fingerprint}
        from app.services.auto_creative_search import current_gate
        gate=await current_gate(session,flow,item) if item.candidate_id else None
        if old.get('status')=='CHECKING_SOURCE' and gate and gate.status not in {'FAILED','REJECT','PASS','WARN'}:
            return old
        if gate and gate.status=='FAILED':record['error']=gate.error_message or record['error']
        if retry and exc.code in {'VIDEO_GATE_REQUIRED','VIDEO_GATE_INCOMPLETE'} and item.source_id and item.candidate_id:
            from app.services.auto_creative_search import request_video_check
            source=await session.get(FlowSource,item.source_id);asset=await session.get(MediaAsset,source.asset_id) if source else None
            candidate=await session.get(CreativeCandidate,item.candidate_id)
            parent=await auto.attach_idea(session,flow,candidate) if candidate else None
            if parent and asset:
                previous=parent.stage
                await request_video_check(session,flow,parent,asset=asset)
                parent.data_json={**parent.data_json,'videoCheckPreviousStage':previous};parent.stage='CHECKING'
                record={'status':'CHECKING_SOURCE','error':'Перепроверяем исходник по новым правилам канала','fingerprint':fingerprint}
        item.data_json={**item.data_json,'publicationCaption':record};return record
    if old.get('fingerprint')==fingerprint and old.get('status') in {'QUEUED','READY'}:return old
    if old.get('fingerprint')==fingerprint and old.get('status')=='FAILED' and not retry:return old
    revision=int(old.get('revision',0))+(1 if retry else 0)
    job=await auto.queue_job(session,flow,'PUBLICATION_CAPTION',item=item,key=f'caption:{item.id}:{fingerprint}:{revision}')
    record={'status':'QUEUED','fingerprint':fingerprint,'revision':revision,'accountId':str(account),
            'previewOutputId':item.preview_output_id,'jobId':str(job.id)}
    item.data_json={**item.data_json,'publicationCaption':record}
    if retry and item.stage=='NEEDS_ATTENTION' and old.get('status')=='FAILED':item.stage='REVIEW';item.error_message=None
    return record


async def approve_auto(session,flow,item):
    from app.services import auto_creatives as auto
    from app.services.auto_creative_search import require_gate
    from app.api.routes.auto_creatives import approve
    from app.schemas.auto_creatives import ReviewInput
    await auto.validate_auto_settings(session,flow);await require_gate(session,flow,item,auto=True)
    if item.qa_json.get('status')!='PASSED' or item.qa_json.get('warnings'):return
    item.data_json={**item.data_json,'approvalOrigin':'AUTO_QA'}
    await approve(item.id,ReviewInput(content_confirmed=True,checks=sorted(auto.REVIEW_CHECKS)),SimpleNamespace(id=flow.user_id),session)


async def on_preview_ready(session,flow,item):
    from app.services.autopilot_config import is_autopilot
    if is_autopilot(flow):return True
    from app.services import auto_creatives as auto
    project=await flow_project(session,flow)
    if not project:return False
    wf=read_workflow(project,flow);state=current(project,wf)
    if not state:return False
    if not state['confirmed']:return True
    if auto.config(flow).execution_mode=='AUTO':
        if not state['active'] or state.get('trialOnly',True):return True
        siblings=list(await session.scalars(select(FlowItem).where(FlowItem.parent_id==item.parent_id,
            FlowItem.kind=='VARIANT',FlowItem.analysis_job_id==item.analysis_job_id)))
        if any(s.stage in {'CREATING','FULL_RENDER'} for s in siblings):return True
        parent=await session.get(FlowItem,item.parent_id) if item.parent_id else None
        if parent and parent.data_json.get('channelAutoSelectedVariant'):return True
        eligible=[s for s in siblings if s.stage=='REVIEW' and s.qa_json.get('status')=='PASSED' and not s.qa_json.get('warnings') and not s.qa_json.get('errors')]
        if not eligible:return True
        item=min(eligible,key=lambda s:(float((s.data_json.get('plan') or {}).get('similarity') or 0),int(s.data_json.get('planIndex',0))))
        if parent:parent.data_json={**parent.data_json,'channelAutoSelectedVariant':str(item.id)}
        if wf.publishing_settings.auto_description and not wf.publishing_settings.caption.strip():await queue_caption(session,flow,item)
        else:await approve_auto(session,flow,item)
    elif item.stage=='REVIEW':await queue_caption(session,flow,item)
    await session.commit();return True


async def run_caption(session,flow,item,job):
    from app.services.studio_caption import generate
    from app.services import auto_creatives as auto
    record=item.data_json.get('publicationCaption') or {}
    if record.get('jobId')!=str(job.id) or item.stage not in {'REVIEW','NEEDS_ATTENTION'}:return
    try:
        result=await generate(session,flow.user_id,flow,item,SimpleNamespace(account_id=uuid.UUID(record['accountId']),preview_output_id=record['previewOutputId']))
    except Exception:
        item.data_json={**item.data_json,'publicationCaption':{**record,'status':'FAILED','error':'Не удалось подготовить описание. Повторите создание описания.'}}
        await session.commit();raise
    item.data_json={**item.data_json,'publicationCaption':{**record,'status':'READY','caption':result['caption'],'createdAt':utcnow().isoformat()}}
    await session.commit()
    if auto.config(flow).execution_mode=='AUTO':await approve_auto(session,flow,item)


async def publication_caption(session,flow,item,account,publishing,fallback):
    from app.services.autopilot_config import is_autopilot
    if is_autopilot(flow) and not item.data_json.get('autopilotLegacy'):
        from app.services.autopilot_actions import final_caption
        return final_caption(flow,item,account.platform.value)
    if not publishing.auto_description or publishing.caption.strip():return fallback
    project=await flow_project(session,flow)
    state=current(project,read_workflow(project,flow)) if project else None
    if not state:return fallback
    record=item.data_json.get('publicationCaption') or {}
    expected=caption_key(flow,item,account.id,state['inputHash'])
    if record.get('status')!='READY' or record.get('fingerprint')!=expected or not record.get('caption','').strip():
        raise Invalid('Дождитесь описания выбранного ролика перед публикацией','PUBLICATION_CAPTION_NOT_READY')
    text=record['caption'];existing={t.casefold().lstrip('#') for t in text.split() if t.startswith('#')}
    tags=['#'+t.lstrip('#') for t in publishing.hashtags if t.lstrip('#').casefold() not in existing]
    return text+('\n\n'+' '.join(tags) if tags else '')
