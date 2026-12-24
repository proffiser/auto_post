"""Selected-only overlays, stale-review protection and the real shared renderer."""
from copy import deepcopy
from uuid import UUID,uuid4
from unittest.mock import AsyncMock
import subprocess
import pytest
from PIL import Image
from sqlalchemy import select,func
from app.db.base import SessionMaker
from app.db.models import User,Account,MediaAsset,StudioProject,StudioProjectAsset,StudioMediaJob,CreativeSource,CreativeVariant,StudioOutput,StudioOutputStatus,Video,VideoStatus,Post,utcnow
from app.db.auto_creative_models import CreativeFlow,FlowSource,FlowItem,CreativeDistribution
from app.services import auto_creatives as service,studio_render
from app.services.creative_diversity import scene_catalog,build_diverse_plans
from app.services.storage import storage
from app.services.ffmpeg import MediaInfo
from app.core.crypto import encrypt
from app.core.config import settings
from app.api.routes import studio


async def fixture(client,monkeypatch,source_path=None):
    monkeypatch.setattr(studio,'enqueue',AsyncMock())
    monkeypatch.setattr(settings,'vmos_only_publishing',False)
    async with SessionMaker() as s:
        owner=await s.scalar(select(User))
        account=Account(user_id=owner.id,login='batch_fixture_'+uuid4().hex[:8],password_encrypted=encrypt('synthetic-password'),platform='tiktok',status='active')
        asset=MediaAsset(user_id=owner.id,type='video',status='ready',source_path=source_path or 'test/source.mp4',filename='source.mp4',mime_type='video/mp4',size_bytes=1000,duration_ms=64000,width=1080,height=1920)
        banner_path=storage.path('test/batch-banner.png');banner_path.parent.mkdir(parents=True,exist_ok=True);Image.new('RGB',(400,100),(255,0,0)).save(banner_path)
        banner=MediaAsset(user_id=owner.id,type='banner',status='ready',source_path='test/batch-banner.png',filename='banner.png',mime_type='image/png',size_bytes=banner_path.stat().st_size,width=400,height=100)
        s.add_all([account,asset,banner]);await s.commit();owner_id,aid,asset_id,banner_id=owner.id,account.id,asset.id,banner.id
    r=await client.post('/auto-creatives/flows',json={'name':'Batch fixture','generationSettings':{'semanticAnalysis':False},'discoverySettings':{'automatic':False,'sources':['manual']},'publishingSettings':{'accountIds':[str(aid)],'windowStart':'00:01','windowEnd':'23:59','timezone':'UTC','randomizeMinutes':0}})
    assert r.status_code==201,r.text
    fid=UUID(r.json()['id'])
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid);flow.status='ACTIVE'
        project=StudioProject(user_id=owner_id,name='Batch project',settings_json={'creativeFlowId':str(fid)})
        s.add(project);await s.flush();s.add(StudioProjectAsset(project_id=project.id,asset_id=asset_id,position=0))
        linked=FlowSource(creative_flow_id=fid,asset_id=asset_id,usage_type='OWNED',rights_confirmed=True)
        source=CreativeSource(user_id=owner_id,asset_id=asset_id,analysis_status='ready')
        job=StudioMediaJob(user_id=owner_id,project_id=project.id,asset_id=asset_id,kind='creative_analysis',status='ready',payload_json={'minSeconds':15,'maxSeconds':30,'similarityThreshold':75})
        s.add_all([linked,source,job]);await s.flush()
        plans=build_diverse_plans(scene_catalog([],[],64),[],64,count=5,minimum=15,maximum=30,asset_id=str(asset_id))
        ids=[]
        for p in plans:
            p.update(flowPrepared=True,creativeFlowId=str(fid))
            variant=CreativeVariant(user_id=owner_id,project_id=project.id,source_id=source.id,analysis_job_id=job.id,plan_index=p['index'],plan_json=p,generation_seed=1234)
            s.add(variant);await s.flush();p['variantId']=str(variant.id)
            output=StudioOutput(project_id=project.id,variant_number=p['index']+1,kind='preview',status='ready',approved=True,output_path='test/preview-'+str(p['index'])+'.mp4',metadata_json={'creative':{**p,'analysisJobId':str(job.id)}})
            s.add(output);await s.flush();variant.preview_output_id=output.id
            item=FlowItem(creative_flow_id=fid,dedup_key='test-'+str(p['index']),kind='VARIANT',stage='REVIEW',title='Variant '+str(p['index']+1),source_id=linked.id,project_id=project.id,analysis_job_id=job.id,variant_id=variant.id,preview_output_id=output.id,
                approved_at=utcnow(),data_json={'plan':p,'planIndex':p['index']},qa_json={'status':'WARNINGS','outputId':output.id,'errors':[],'reviewChecks':sorted(service.REVIEW_CHECKS),'reviewHash':service.render_identity(p)})
            s.add(item);await s.flush();ids.append(item.id)
        job.result_json={'plans':plans,'duration':64};await s.commit()
        return {'flow':fid,'items':ids,'banner':banner_id,'owner':owner_id,'account':aid,'job':job.id}


def placement(asset):return {'assetId':str(asset),'rightsConfirmed':True,'xPct':20,'yPct':60,'widthPct':40,'heightPct':10,'mode':'STATIC_BOTTOM','startSec':0}


async def test_banner_changes_only_selected_and_is_atomic(auth_client,monkeypatch):
    data=await fixture(auth_client,monkeypatch);chosen=data['items'][:2]
    async with SessionMaker() as s:
        untouched=deepcopy((await s.get(FlowItem,data['items'][2])).data_json)
    applied=await auth_client.post(f"/auto-creatives/flows/{data['flow']}/items/banner",json={'itemIds':list(map(str,chosen)),'banner':placement(data['banner'])})
    assert applied.status_code==202,applied.text
    assert applied.json()['updated']==2
    async with SessionMaker() as s:
        job=await s.get(StudioMediaJob,data['job'])
        assert sum('bannerOverlay' in p for p in job.result_json['plans'])==2
        for iid in chosen:
            item=await s.get(FlowItem,iid)
            assert item.stage=='CREATING' and not item.approved_at and not item.qa_json and item.preview_output_id is None
            assert item.data_json['plan']['bannerOverlay']==placement(data['banner'])
            assert item.data_json['plan']['version']==2
        item=await s.get(FlowItem,data['items'][2]);assert item.data_json==untouched and item.stage=='REVIEW'
    repeated=await auth_client.post(f"/auto-creatives/flows/{data['flow']}/items/banner",json={'itemIds':list(map(str,chosen)),'banner':placement(data['banner'])})
    assert repeated.status_code==202 and repeated.json()['updated']==0
    bad=await auth_client.post(f"/auto-creatives/flows/{data['flow']}/items/banner",json={'itemIds':[str(data['items'][2])],'banner':{**placement(data['banner']),'rightsConfirmed':False}})
    assert bad.status_code==422
    async with SessionMaker() as s:assert (await s.get(FlowItem,data['items'][2])).data_json==untouched


async def test_batch_cannot_cross_flows_or_accept_invalid_geometry(auth_client,monkeypatch):
    a=await fixture(auth_client,monkeypatch);b=await fixture(auth_client,monkeypatch)
    response=await auth_client.post(f"/auto-creatives/flows/{a['flow']}/items/banner",json={'itemIds':[str(a['items'][0]),str(b['items'][0])],'banner':placement(a['banner'])})
    assert response.status_code==404
    response=await auth_client.post(f"/auto-creatives/flows/{a['flow']}/items/banner",json={'itemIds':[str(a['items'][0])],'banner':{**placement(a['banner']),'xPct':90}})
    assert response.status_code==422
    async with SessionMaker() as s:assert (await s.get(FlowItem,a['items'][0])).stage=='REVIEW'


async def test_foreign_banner_cannot_change_any_selected_item(auth_client,monkeypatch):
    data=await fixture(auth_client,monkeypatch)
    async with SessionMaker() as s:
        other=User(email='banner-other@example.invalid',password_hash='unused-test-hash',name='Other');s.add(other);await s.flush()
        banner=MediaAsset(user_id=other.id,type='banner',status='ready',source_path='test/batch-banner.png',filename='private.png',mime_type='image/png',size_bytes=100,width=400,height=100)
        s.add(banner);await s.commit();bid=banner.id
    response=await auth_client.post(f"/auto-creatives/flows/{data['flow']}/items/banner",json={'itemIds':list(map(str,data['items'][:2])),'banner':placement(bid)})
    assert response.status_code==422 and response.json()['code']=='INVALID_BANNER'
    async with SessionMaker() as s:
        for iid in data['items'][:2]:assert (await s.get(FlowItem,iid)).stage=='REVIEW'


async def test_banner_updates_multiple_projects_without_changing_other_variants(auth_client,monkeypatch):
    a=await fixture(auth_client,monkeypatch);b=await fixture(auth_client,monkeypatch)
    async with SessionMaker() as s:
        for item in await s.scalars(select(FlowItem).where(FlowItem.creative_flow_id==b['flow'])):
            item.creative_flow_id=a['flow'];item.dedup_key='other-'+item.dedup_key
        source=await s.scalar(select(FlowSource).where(FlowSource.creative_flow_id==b['flow']));source.creative_flow_id=a['flow']
        await s.commit()
    response=await auth_client.post(f"/auto-creatives/flows/{a['flow']}/items/banner",json={'itemIds':[str(a['items'][0]),str(b['items'][0])],'banner':placement(a['banner'])})
    assert response.status_code==202,response.text
    async with SessionMaker() as s:
        for fixture_data in [a,b]:
            chosen=await s.get(FlowItem,fixture_data['items'][0]);unchosen=await s.get(FlowItem,fixture_data['items'][1])
            assert chosen.data_json['plan']['bannerOverlay']==placement(a['banner'])
            assert unchosen.stage=='REVIEW' and 'bannerOverlay' not in unchosen.data_json['plan']


async def request_data(data):
    async with SessionMaker() as s:
        return {'itemIds':list(map(str,data['items'][:2])),'previewOutputIds':{str(i):(await s.get(FlowItem,i)).preview_output_id for i in data['items'][:2]},'contentConfirmed':True,'checks':sorted(service.REVIEW_CHECKS)}


async def test_stale_review_and_qa_failure_roll_back_whole_selection(auth_client,monkeypatch):
    data=await fixture(auth_client,monkeypatch);request=await request_data(data)
    request['previewOutputIds'][str(data['items'][1])]=-1
    response=await auth_client.post(f"/auto-creatives/flows/{data['flow']}/items/submit",json=request)
    assert response.status_code==409 and response.json()['code']=='CREATIVE_PREVIEW_STALE',response.text
    request=await request_data(data)
    async with SessionMaker() as s:
        item=await s.get(FlowItem,data['items'][1]);item.qa_json={'status':'FAILED','errors':['invalid']};await s.commit()
    response=await auth_client.post(f"/auto-creatives/flows/{data['flow']}/items/submit",json=request)
    assert response.status_code==422 and response.json()['code']=='QA_FAILED'
    async with SessionMaker() as s:
        assert (await s.get(FlowItem,data['items'][0])).stage=='REVIEW'
        assert await s.scalar(select(func.count()).select_from(Post))==0


async def test_selected_approval_queues_render_and_then_existing_scheduler(auth_client,monkeypatch):
    data=await fixture(auth_client,monkeypatch);request=await request_data(data)
    response=await auth_client.post(f"/auto-creatives/flows/{data['flow']}/items/submit",json=request)
    assert response.status_code==202,response.text
    assert response.json()['rendering']==2
    repeated=await auth_client.post(f"/auto-creatives/flows/{data['flow']}/items/submit",json=request)
    assert repeated.status_code==202 and repeated.json()['rendering']==0,repeated.text
    monkeypatch.setattr(service.ff,'probe',AsyncMock(return_value=MediaInfo(duration=20,width=1080,height=1920,video_codec='h264',audio_codec='aac')))
    monkeypatch.setattr(service.ff,'run',AsyncMock(return_value=''))
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow'])
        # A later selection change must not redirect this accepted batch.
        pub={**flow.settings_json['publishingSettings'],'accountIds':[]};flow.settings_json={**flow.settings_json,'publishingSettings':pub};await s.commit()
        for iid in data['items'][:2]:
            item=await s.get(FlowItem,iid)
            assert item.stage=='FULL_RENDER' and item.data_json['distributionSnapshot']['accountIds']==[str(data['account'])]
            await service.advance_item(s,flow,item)
            output=await s.get(StudioOutput,item.output_id)
            video=Video(user_id=data['owner'],name='batch variant',status=VideoStatus.ready,duration_sec=20,structure_json={'studioOutputId':output.id,'creativeFlowId':str(flow.id)})
            s.add(video);await s.flush();output.video_id=video.id;output.output_path='test/final.mp4';output.status=StudioOutputStatus.ready;await s.commit()
            await service.advance_item(s,flow,item)
            assert item.stage=='SCHEDULED',item.error_message
        assert await s.scalar(select(func.count()).select_from(CreativeDistribution))==2
        assert await s.scalar(select(func.count()).select_from(Post))==2
        assert (await s.get(FlowItem,data['items'][2])).stage=='REVIEW'


@pytest.mark.real_ffmpeg
async def test_same_banner_is_present_only_on_selected_actual_previews(auth_client,monkeypatch,tmp_path):
    from app.services import ffmpeg as ff
    source=storage.path('test/batch-real.mp4');source.parent.mkdir(parents=True,exist_ok=True)
    subprocess.run([ff.ffmpeg_bin(),'-v','error','-f','lavfi','-i','color=blue:s=180x320:r=12:d=64','-c:v','libx264','-preset','ultrafast','-y',str(source)],check=True,capture_output=True,timeout=30)
    data=await fixture(auth_client,monkeypatch,'test/batch-real.mp4')
    response=await auth_client.post(f"/auto-creatives/flows/{data['flow']}/items/banner",json={'itemIds':list(map(str,data['items'][:2])),'banner':placement(data['banner'])})
    assert response.status_code==202,response.text
    colors=[]
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow'])
        for index,iid in enumerate(data['items'][:3]):
            item=await s.get(FlowItem,iid)
            if index==2:
                previous=await s.get(StudioOutput,item.preview_output_id)
                previous.status=StudioOutputStatus.queued;previous.output_path=None;previous.approved=False
                item.preview_output_id=None;item.stage='CREATING';await s.commit()
            await service.advance_item(s,flow,item);oid=item.preview_output_id
            await studio_render._render_one(oid)
            output=await s.get(StudioOutput,oid);await s.refresh(output)
            assert output.status.value=='ready',output.error_message
            raw=subprocess.run([ff.ffmpeg_bin(),'-v','error','-ss','1','-i',str(storage.path(output.output_path)),'-frames:v','1','-f','rawvideo','-pix_fmt','rgb24','pipe:1'],check=True,capture_output=True,timeout=30).stdout
            at=(int(640*.65)*360+int(360*.3))*3;colors.append(tuple(raw[at:at+3]))
    assert all(r>200 and g<60 and b<60 for r,g,b in colors[:2]),colors
    assert colors[2][2]>180 and colors[2][0]<60,colors
