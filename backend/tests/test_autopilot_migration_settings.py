"""Migration prepopulates existing choices and leaves the original flow intact."""
from copy import deepcopy
from uuid import uuid4
import pytest
from pydantic import ValidationError
from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import StudioProject
from app.db.auto_creative_models import CreativeFlow
from app.schemas.autopilot import AutopilotInput
from test_auto_creatives import seed


@pytest.mark.parametrize('saved_workflow',[False,True])
async def test_migration_retains_design_generation_and_publication_choices(auth_client,monkeypatch,saved_workflow):
    owner,account,asset,fid=await seed(auth_client)
    monkeypatch.setattr(settings,'auto_creatives_v2_enabled',True)
    banner={'assetId':str(uuid4()),'rightsConfirmed':False,'mode':'LATE_BANNER','startSec':5,
        'xPct':15,'yPct':65,'widthPct':70,'heightPct':10}
    generation={'variants':5,'minSeconds':18,'maxSeconds':42,'captionStyle':'MINIMAL','cta':'See more'}
    localization={'translate':True,'targetLanguage':'en','sourceLanguage':'ru','voiceover':True,'subtitles':True}
    publishing={'accountIds':[str(account)],'perAccountDaily':2,'windowStart':'13:00','windowEnd':'22:00',
        'randomizeMinutes':20,'timezone':'America/New_York','autoDescription':False,
        'caption':'Existing caption','hashtags':['nature'],'savedViewId':str(uuid4())}
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,fid);flow.status='PAUSED'
        flow.settings_json={**flow.settings_json,'generationSettings':generation,'localizationSettings':localization,
            'publishingSettings':publishing,'bannerSettings':banner}
        if saved_workflow:
            session.add(StudioProject(user_id=owner,name='Saved workflow',settings_json={
                'workflowVersion':1,'creativeFlowId':str(fid),'workflow':{
                    'name':'Saved workflow','platforms':['instagram'],'variantSettings':{**generation,'variants':4},
                    'designSettings':{'captionStyle':'KARAOKE','cta':'Saved CTA','banner':banner,'localization':localization},
                    'publishingSettings':{**publishing,'windowStart':'12:00'},
                    'searchBrief':{'topicDescription':'Aesthetic travel scenery'},
                    'channelProfile':{'description':'Aesthetic travel scenery',
                        'sourceChannelIds':['UC'+'a'*22],'positiveExamples':[{'itemId':str(uuid4()),'comment':'Visual style'}]}}}))
        before=deepcopy(flow.settings_json);await session.commit()
    response=await auth_client.get(f'/auto-creatives/flows/{fid}/migration-preview')
    assert response.status_code==200,response.text
    cfg=response.json()['configuration'];pub=cfg['publishing'];design=cfg['design']
    assert cfg['variantsPerIdea']==(4 if saved_workflow else 5)
    assert (cfg['minSeconds'],cfg['maxSeconds'])==(18,42)
    assert design['banner']=={**banner,'endSec':None} if saved_workflow else design['banner']==banner
    assert design['banner']['rightsConfirmed'] is False
    assert design['captionStyle']==('KARAOKE' if saved_workflow else 'MINIMAL')
    assert design['cta']==('Saved CTA' if saved_workflow else 'See more')
    assert design['localization']['voiceover'] and design['localization']['translate']
    for key in ('accountIds','savedViewId','randomizeMinutes','timezone','caption','hashtags','autoDescription'):
        actual='savedViewIds' if key=='savedViewId' else key
        assert pub[actual]==([publishing[key]] if key=='savedViewId' else publishing[key])
    assert pub['postsPerDay']==2 and pub['windowEnd']=='22:00'
    assert pub['windowStart']==('12:00' if saved_workflow else '13:00')
    assert cfg['approvalMode']=='CALIBRATION' and cfg['calibrationTarget']==10
    assert cfg['strategy']['sourceRightsConfirmed'] is False
    if saved_workflow:
        assert cfg['strategy']['sourceChannelIds']==['UC'+'a'*22]
        assert cfg['strategy']['positiveExamples'][0]['comment']=='Visual style'
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,fid)
        assert flow.settings_json==before and flow.status=='PAUSED'


async def test_incompatible_legacy_window_is_not_silently_changed_or_saved(auth_client,monkeypatch):
    _,_,_,fid=await seed(auth_client)
    monkeypatch.setattr(settings,'auto_creatives_v2_enabled',True)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,fid);before=deepcopy(flow.settings_json)
        flow.settings_json={**before,'publishingSettings':{'perAccountDaily':10,'windowStart':'18:00',
            'windowEnd':'20:00','randomizeMinutes':5,'timezone':'UTC'}}
        before=deepcopy(flow.settings_json);await session.commit()
    response=await auth_client.get(f'/auto-creatives/flows/{fid}/migration-preview')
    assert response.status_code==200,response.text
    cfg=response.json()['configuration'];assert cfg['publishing']['postsPerDay']==10
    assert cfg['publishing']['windowStart']=='18:00' and cfg['publishing']['windowEnd']=='20:00'
    cfg['campaignId']=str(uuid4())
    with pytest.raises(ValidationError):AutopilotInput.model_validate(cfg)
    async with SessionMaker() as session:assert (await session.get(CreativeFlow,fid)).settings_json==before
