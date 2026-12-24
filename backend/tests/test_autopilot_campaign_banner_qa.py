"""Real shared image-overlay graph and decoded frames; AI responses are explicit fixtures."""
import io,json,subprocess
from uuid import uuid4
from PIL import Image,ImageDraw
import pytest
from app.schemas.creative_search import SearchBrief
from app.services import ffmpeg as ff,video_suitability as gate
from app.services.image_overlays import ImageOverlay,Asset,build_graph
from app.services.storage import storage
from test_creative_search_gate import result


@pytest.fixture(scope='module')
def graphic_files():
    folder=storage.path('fixtures/campaign-graphic-'+str(uuid4()));folder.mkdir(parents=True)
    banner=folder/'banner.png';wrong=folder/'changed.png'
    for path,color in ((banner,'#142850'),(wrong,'#d44010')):
        image=Image.new('RGB',(600,150),color);draw=ImageDraw.Draw(image)
        for n in range(6):draw.rectangle((30+n*90,30,65+n*90,115),fill=(255,200-n*20,30+n*25))
        image.save(path)
    overlay={'type':'image','assetId':'fixture','xPct':10,'yPct':70,'widthPct':80,'heightPct':15,'startSec':0,'endSec':3}
    files={}
    for mode in ('own','missing','foreign'):
        path=folder/(mode+'.mp4')
        command=[ff.ffmpeg_bin(),'-v','error','-f','lavfi','-i','testsrc2=size=1080x1920:rate=10:duration=3',
            '-f','lavfi','-i','sine=frequency=440:duration=3']
        parts=[];label='0:v'
        if mode!='missing':
            image=ImageOverlay(asset_id='fixture',x_pct=10,y_pct=70,width_pct=80,height_pct=15,start=0,end=3)
            inputs,parts,label=build_graph([(image,Asset(banner,600,150))],base_label='0:v',first_input=2,duration=3)
            command+=inputs
        if mode=='foreign':
            parts.append(f'[{label}]drawbox=x=54:y=192:w=162:h=96:color=red:t=fill[foreign]');label='foreign'
        parts.append(f'[{label}]scale=540:960[final]')
        command+=['-filter_complex',';'.join(parts),'-map','[final]','-map','1:a','-c:v','libx264','-preset','ultrafast',
            '-crf','18','-c:a','aac','-t','3','-y',str(path)]
        subprocess.run(command,check=True,capture_output=True,timeout=60);files[mode]=path
    return {'videos':files,'banner':banner,'wrong':wrong,'overlay':overlay}


@pytest.mark.parametrize('mode,reference,expected',[('own','banner','PASS'),('missing','banner','REJECT'),
    ('own','wrong','REJECT'),('foreign','banner','REJECT')])
async def test_actual_campaign_pixels_are_required_and_do_not_approve_other_logos(graphic_files,monkeypatch,mode,reference,expected):
    files=graphic_files;private={'path':str(files[reference]),'assetId':'fixture','overlay':files['overlay']}
    seen=[]
    async def model(cls,name,content,*args,**kwargs):
        payload=json.loads(content[0]['text'])
        if name=='autocreative_final_qa':
            from app.services.unified_video_gate import UnifiedVideoGateResult
            assert '_campaignBanner' not in payload['renderContext']
            assert str(files[reference]) not in json.dumps(payload),'Private backend paths must not enter model requests'
            seen.append(payload.get('campaignGraphicEvidence'))
            indexes=list(range(len(payload['timestamps'])))
            overlays=[] if mode=='missing' else [{'type':'AD_BANNER','text':'Campaign graphic',
                'box':[.1,.7,.8,.15],'frames':indexes,'confidence':.98}]
            if mode=='foreign':overlays.append({'type':'CHANNEL_LOGO','text':'@foreign',
                'box':[.05,.1,.15,.05],'frames':indexes,'confidence':.98})
            return UnifiedVideoGateResult.model_validate({'decision':'PASS','content_type':'LIFESTYLE','media_kind':'LIVE_ACTION',
                'language':'any','topic_match_score':90,'format_match_score':90,'hook_score':90,'payoff_score':90,
                'quality_score':90,'croppability_score':95,'has_foreign_watermark':mode=='foreign',
                'has_ad_banner':mode!='missing','has_platform_ui':False,'has_baked_captions':False,'uncertain':False,
                'reason_codes':['VISUAL_FLOW'],'overlays':overlays})
        if cls is gate.FrameBatch:
            rows=[]
            for fid in payload['frameIds']:
                overlays=[] if mode=='missing' else [gate.FrameOverlay(type='AD_BANNER',text='Campaign graphic',
                    bounding_box=[.1,.7,.8,.15],confidence=.98)]
                if mode=='foreign':overlays.append(gate.FrameOverlay(type='CHANNEL_LOGO',text='@foreign',
                    bounding_box=[.05,.1,.15,.05],confidence=.98))
                rows.append(gate.FrameObservation(frame_id=fid,summary='Fixture',main_subject_box=[.2,.2,.3,.3],overlays=overlays))
            return cls(frames=rows)
        assert '_campaignBanner' not in payload['generatedRenderContext']
        assert str(files[reference]) not in json.dumps(payload),'Private backend paths must not enter model requests'
        seen.append(payload.get('campaignGraphicEvidence'));return result()
    monkeypatch.setattr(gate,'ask_model',model);monkeypatch.setattr(gate,'ocr_frame',lambda _:[])
    from app.services import creative_search
    monkeypatch.setattr(creative_search,'ask_model',model)
    checked=await gate.VideoSuitabilityAnalyzer().analyze(files['videos'][mode],SearchBrief(overlay_policy='BLOCK_ALL_FOREIGN'),
        owner=uuid4(),flow_id=uuid4(),scenes=[],render_context={'_campaignBanner':private,'expectedText':''})
    assert checked['decision']==expected,checked['reasons']
    assert seen and checked['campaign_graphic_evidence']
    if mode=='own' and reference=='banner':
        assert checked['campaign_graphic_evidence']['status']=='PASS'
        assert checked['approved_render_graphics'] and not checked['has_ad_banner']
    if mode=='foreign':
        assert checked['campaign_graphic_evidence']['status']=='PASS'
        assert any(o['type']=='CHANNEL_LOGO' for o in checked['overlays'])


async def test_campaign_reference_requires_owned_asset_and_confirmed_rights(auth_client,graphic_files):
    from sqlalchemy import select
    from app.db.base import SessionMaker
    from app.db.models import User,MediaAsset,StudioAssetType,StudioAssetStatus
    from app.core.errors import Invalid
    from app.services.creative_banner_evidence import trusted_context
    async with SessionMaker() as session:
        owner=await session.scalar(select(User.id))
        path=graphic_files['banner']
        asset=MediaAsset(user_id=owner,type=StudioAssetType.image,status=StudioAssetStatus.ready,source_path=str(path.relative_to(storage.path(''))),
            filename='campaign.png',mime_type='image/png',size_bytes=path.stat().st_size)
        session.add(asset);await session.flush()
        banner={**graphic_files['overlay'],'assetId':str(asset.id),'mode':'STATIC_BOTTOM','rightsConfirmed':False}
        banner.pop('type');plan={'duration':3,'bannerOverlay':banner}
        with pytest.raises(Invalid):await trusted_context(session,owner,plan)
        plan['bannerOverlay']['rightsConfirmed']=True
        assert (await trusted_context(session,owner,plan))['assetId']==str(asset.id)
        with pytest.raises(Invalid):await trusted_context(session,uuid4(),plan)
