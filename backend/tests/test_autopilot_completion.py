"""Missing product connections: post-calibration mode, examples and actionable feedback."""
from uuid import UUID,uuid4
import pytest
from sqlalchemy import select
from app.db.base import SessionMaker
from app.db.models import MediaAsset,User
from app.db.auto_creative_models import CreativeFlow,FlowItem
from app.services.autopilot_config import configuration,effective_approval_mode,state,update_state
from test_autopilot_contract import setup
from test_autopilot_actions import reviewed_fixture


@pytest.mark.parametrize('selected',['WARNINGS_ONLY','AUTO'])
async def test_selected_mode_takes_effect_only_after_calibration(auth_client,monkeypatch,selected):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(data['id']))
        value=state(flow)['configuration'];value['afterCalibration']=selected
        update_state(flow,configuration=value,calibrationCompleted=9)
        assert effective_approval_mode(flow)=='CALIBRATION'
        update_state(flow,calibrationCompleted=10)
        assert effective_approval_mode(flow)==selected


async def test_negative_examples_reach_search_brief_and_owned_file_evidence(auth_client,monkeypatch):
    from app.services.autopilot_preferences import search_preferences
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(data['id']))
        asset=MediaAsset(user_id=flow.user_id,type='video',status='ready',source_path='fixtures/example.mp4',filename='Avoid rushed montage',mime_type='video/mp4',size_bytes=100)
        s.add(asset);await s.flush()
        value=state(flow)['configuration'];value['strategy']['negativeExamples']=[{'assetId':str(asset.id),'comment':'Avoid rapid unrelated cuts'}]
        update_state(flow,configuration=value)
        evidence=await search_preferences(s,flow)
        assert evidence[0]['type']=='NEGATIVE_EXAMPLE' and evidence[0]['title']==asset.filename
        assert evidence[0]['basis']=='FILE_METADATA_ONLY'
        assert await search_preferences(s,flow)==evidence
        from app.services.autopilot_config import legacy_settings
        from app.schemas.autopilot import CampaignProfile
        flow.settings_json=legacy_settings(configuration(flow),CampaignProfile.model_validate(state(flow)['campaignSnapshot']),flow.settings_json)
        from app.services.auto_creative_search import brief_for
        assert brief_for(flow).negative_examples[0]['asset_id']==str(asset.id)


async def test_feedback_for_own_uploaded_variant_is_not_lost_without_candidate(auth_client,monkeypatch):
    data=await reviewed_fixture(auth_client,monkeypatch)
    response=await auth_client.post('/auto-creatives/items/bulk-action',json={'itemIds':[str(data['item'])],'action':'reject','reason':'BAD_AUDIO','comment':'Abrupt music change'})
    assert response.status_code==200 and response.json()['items'][0]['ok'],response.text
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);item=await s.get(FlowItem,data['item'])
        assert item.stage=='REJECTED' and state(flow)['editingFeedback'][-1]['type']=='BAD_AUDIO'
        assert state(flow)['contentFeedback'][-1]['comment']=='Abrupt music change'


async def test_example_picker_returns_only_current_owner_files(auth_client,monkeypatch):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,UUID(data['id']))
        other=User(email='example-outsider@example.test',name='Other',password_hash='fixture')
        s.add(other);await s.flush()
        for owner,name in [(flow.user_id,'own.mp4'),(other.id,'private-other.mp4')]:
            s.add(MediaAsset(user_id=owner,type='video',status='ready',source_path='fixtures/'+name,filename=name,mime_type='video/mp4',size_bytes=100))
        await s.commit()
    response=await auth_client.get('/auto-creatives/examples');assert response.status_code==200,response.text
    assert [a['title'] for a in response.json()['assets']]==['own.mp4']


@pytest.mark.parametrize('measured,expected',[(None,None),(0,'UNDERPERFORMER'),(50,'UNDERPERFORMER'),(300,'NORMAL'),(350,'PROMISING'),(401,'WINNER'),(1601,'OUTLIER')])
def test_five_performance_classes_preserve_missing_data(measured,expected):
    from app.services.autopilot_performance import classify_measurement
    assert classify_measurement(measured,[100,200,300,400,500])==expected
    assert classify_measurement(measured,[100]) is None


async def test_far_future_posts_do_not_make_five_day_buffer_look_full(auth_client,monkeypatch):
    from datetime import timedelta
    from app.db.models import utcnow
    from app.db.autopilot_models import AutoCreativePlacement
    from app.services.autopilot_accounts import selected_accounts
    from app.services.autopilot_views import buffer_state
    data=await reviewed_fixture(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);account=(await selected_accounts(s,flow))[0]
        s.add(AutoCreativePlacement(flow_id=flow.id,item_id=data['item'],account_id=account.id,platform='instagram',scheduled_at=utcnow()+timedelta(days=30),status='SCHEDULED',post_id=None))
        await s.flush();result=await buffer_state(s,flow)
        assert result['requiredCount']==15 and result['missingCount']==14 and result['scheduledCount']==0 and result['plannedCount']==0
        assert result['inProgressCount']==1


async def test_skip_is_not_negative_quality_feedback(auth_client,monkeypatch):
    data=await reviewed_fixture(auth_client,monkeypatch)
    response=await auth_client.post('/auto-creatives/items/bulk-action',json={'itemIds':[str(data['item'])],'action':'skip'})
    assert response.status_code==200 and response.json()['items'][0]['ok'],response.text
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);item=await s.get(FlowItem,data['item'])
        assert item.stage=='SKIPPED' and not state(flow).get('editingFeedback')


async def test_scheduled_slot_can_change_account_without_a_second_post(auth_client,monkeypatch):
    from test_autopilot_publishing import publication_fixture
    from app.services.autopilot_actions import publish_placement
    from app.services.autopilot_schedule import change_placement
    from app.schemas.autopilot import CalendarChange
    from app.db.autopilot_models import AutoCreativePlacement
    from app.db.auto_creative_models import CreativeDistribution
    from app.db.models import Account,Post,Platform
    from sqlalchemy import func
    data=await publication_fixture(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);placement=await s.get(AutoCreativePlacement,data['placement'])
        await publish_placement(s,flow,placement);await s.commit();post_id=placement.post_id
        first=await s.get(Account,data['account'])
        second=Account(user_id=flow.user_id,platform=Platform.instagram,login='second-account',password_encrypted='fixture',status='active',session_data={'fixture':True})
        s.add(second);await s.flush()
        value=state(flow)['configuration'];value['publishing'].update(accountIds=[str(first.id),str(second.id)],windowStart='00:01',windowEnd='23:59',randomizeMinutes=0)
        update_state(flow,configuration=value)
        await change_placement(s,flow,CalendarChange(placement_id=placement.id,account_id=second.id,version=placement.version),[first,second]);await s.commit()
        assert (await s.get(Post,post_id)).account_id==second.id
        assert await s.scalar(select(func.count()).select_from(Post))==1
        assert (await s.scalar(select(CreativeDistribution))).account_id==second.id


def test_platform_baselines_and_null_metrics_are_not_pooled():
    from app.schemas.autopilot import AutopilotInput
    from app.services.autopilot_performance import rule_for,snapshot_value,value_at_age
    from types import SimpleNamespace
    from datetime import UTC,datetime,timedelta
    cfg=SimpleNamespace(winner_rules={})
    assert rule_for(cfg,'tiktok').age_hours==6
    assert rule_for(cfg,'instagram').age_hours==24
    start=datetime(2026,12,1,tzinfo=UTC);post=SimpleNamespace(actual_time=start)
    unavailable=SimpleNamespace(views=500,extra_json={},observed_at=start+timedelta(hours=24))
    measured=SimpleNamespace(views=500,extra_json={'clicks':0,'completion_rate':.8},observed_at=start+timedelta(hours=24))
    assert snapshot_value(unavailable,'ctr') is None
    assert snapshot_value(measured,'ctr')==0
    assert value_at_age(post,[measured],6) is None
    assert value_at_age(post,[measured],24,'completion_rate')==.8


async def test_channel_links_use_existing_provider_and_never_fetch_arbitrary_urls(auth_client,monkeypatch):
    from app.services.creative_mining_provider import YouTubeProvider
    from unittest.mock import AsyncMock
    from app.core.config import settings
    monkeypatch.setattr(settings,'auto_creatives_v2_enabled',True)
    monkeypatch.setattr(settings,'youtube_api_key','fixture-key')
    resolve=AsyncMock(return_value='UC'+'a'*22);monkeypatch.setattr(YouTubeProvider,'resolve_channel',resolve)
    response=await auth_client.post('/auto-creatives/source-channels/resolve',json={'values':['https://www.youtube.com/@MyChannel/videos']})
    assert response.status_code==200,response.text
    assert response.json()['channelIds']==['UC'+'a'*22];resolve.assert_awaited_once_with('@MyChannel')
    response=await auth_client.post('/auto-creatives/source-channels/resolve',json={'values':['https://127.0.0.1/private']})
    assert response.status_code==422 and resolve.await_count==1


def test_frozen_frame_check_does_not_confuse_coarse_hash_with_exact_pixels():
    from app.services.autopilot_visual_qa import frozen_tail,opening_similarity
    assert not frozen_tail({'tail':['0000']*3})
    assert not frozen_tail({'tail':['0000']*3,'tailPixels':['a','b','c']})
    assert frozen_tail({'tailPixels':['a']*3})
    assert opening_similarity({'opening':['0000000000000000']*3},{'opening':['ffffffffffffffff']*3})==0


async def test_existing_edit_preferences_rank_real_plans_without_changing_boundaries(monkeypatch):
    from app.services.autopilot_preferences import prefer_plans
    from app.services import creative_search
    from copy import deepcopy
    plans=[{'segments':[{'start':0,'end':10}],'duration':10},{'segments':[{'start':5,'end':20}],'duration':15}]
    original=deepcopy(plans)
    async def rank(cls,*args,**kwargs):
        value=cls(ordered_ids=[1,0],explanation='Prefer a continuous quiet opening');kwargs['validate'](value);return value
    monkeypatch.setattr(creative_search,'ask_model',rank)
    result=await prefer_plans(plans,{'flowId':str(uuid4()),'exampleEvidence':[{'type':'NEGATIVE_EXAMPLE','comment':'Avoid fast cuts'}]},[],owner=uuid4())
    assert [p['segments'] for p in result]==[original[1]['segments'],original[0]['segments']]
    assert result[0]['preferenceEvidence']['exampleCount']==1


async def test_failed_automatic_approval_does_not_stop_next_item(auth_client,monkeypatch):
    from app.services import autopilot_actions,autopilot_service,autopilot_schedule
    from app.services.autopilot_orchestrator import reconcile
    from app.core.errors import Invalid
    from unittest.mock import AsyncMock
    data=await reviewed_fixture(auth_client,monkeypatch)
    calls=[]
    async def approve(session,flow,item):
        calls.append(item.id)
        if item.id==data['item']:
            item.title='This partial change must roll back'
            await session.flush()
            raise Invalid('Source check changed','VIDEO_GATE_REQUIRED')
        item.title='Second item progressed'
    monkeypatch.setattr(autopilot_actions,'auto_approve',approve)
    monkeypatch.setattr(autopilot_service,'automatic_blockers',AsyncMock(return_value=[]))
    monkeypatch.setattr(autopilot_schedule,'reserve',AsyncMock(return_value=[]))
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);first=await s.get(FlowItem,data['item'])
        original=first.title
        second=FlowItem(creative_flow_id=flow.id,dedup_key='second-variant',kind='VARIANT',stage='REVIEW',title='Second',
            data_json=dict(first.data_json),qa_json=dict(first.qa_json))
        s.add(second);update_state(flow,calibrationCompleted=10);await s.flush()
        second_id=second.id
        await reconcile(s,flow,search=False);await s.commit()
        assert set(calls)=={first.id,second_id}
        assert first.title==original and second.title=='Second item progressed'


async def test_one_unready_account_does_not_block_eligible_account_pool(auth_client,monkeypatch):
    from app.services.autopilot_service import automatic_blockers
    data=await reviewed_fixture(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow'])
        reasons=await automatic_blockers(s,flow,accounts=['ready','offline'],ready=['ready'])
        assert not any('аккаунт' in value for value in reasons)
        empty=await automatic_blockers(s,flow,accounts=['offline'],ready=[])
        assert any('аккаунт' in value for value in empty)


def test_removed_ai_limit_reopens_budget_failures_on_same_day(monkeypatch):
    from app.core.config import settings
    from app.db.models import utcnow
    from app.services.auto_creative_search import stale_ai_limit_failure
    from types import SimpleNamespace
    monkeypatch.setattr(type(settings),'effective_mining_ai_limit',lambda self:0)
    gate=SimpleNamespace(status='FAILED',error_code='AI_ANALYSIS_FAILED',error_message='Дневной лимит AI-проверок исчерпан',finished_at=utcnow())
    assert stale_ai_limit_failure(gate)
    gate.error_message='Other failure'
    assert not stale_ai_limit_failure(gate)


async def test_calendar_refuses_changes_when_publication_may_already_exist(auth_client,monkeypatch):
    from test_autopilot_publishing import publication_fixture
    from app.services.autopilot_actions import publish_placement
    from app.services.autopilot_schedule import change_placement
    from app.services.autopilot_accounts import selected_accounts
    from app.schemas.autopilot import CalendarChange
    from app.db.autopilot_models import AutoCreativePlacement
    from app.db.models import Post
    from app.core.errors import Conflict
    data=await publication_fixture(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);placement=await s.get(AutoCreativePlacement,data['placement'])
        await publish_placement(s,flow,placement);await s.commit()
        post=await s.get(Post,placement.post_id);post.external_ref='platform-proof-must-not-be-reset'
        with pytest.raises(Conflict) as exc:
            await change_placement(s,flow,CalendarChange(placement_id=placement.id,paused=True,version=placement.version),await selected_accounts(s,flow))
        assert exc.value.code=='PUBLICATION_REVIEW_REQUIRED'
        assert post.external_ref=='platform-proof-must-not-be-reset' and placement.status=='SCHEDULED'


async def test_music_design_requires_owned_asset_and_explicit_rights(auth_client,monkeypatch):
    from app.services.autopilot_campaigns import validate_assets
    from app.schemas.autopilot import CampaignProfile,DesignProfile
    from app.db.models import StudioAssetType,StudioAssetStatus
    from app.core.errors import Invalid
    data=await reviewed_fixture(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow'])
        music=MediaAsset(user_id=flow.user_id,type=StudioAssetType.music,status=StudioAssetStatus.ready,source_path='fixtures/music.wav',filename='Music.wav',mime_type='audio/wav',size_bytes=100)
        s.add(music);await s.flush()
        campaign=CampaignProfile.model_validate(state(flow)['campaignSnapshot'])
        value=campaign.model_copy(update={'design':DesignProfile(music_asset_id=music.id)})
        with pytest.raises(Invalid):await validate_assets(s,flow.user_id,value)
        value.design.music_rights_confirmed=True
        await validate_assets(s,flow.user_id,value)
        with pytest.raises(Invalid):await validate_assets(s,uuid4(),value)


def test_bulk_audio_style_changes_actual_render_settings():
    from app.services.creative_design import apply_design
    from app.schemas.autopilot import DesignProfile
    plan={'audioPlan':{'enabled':True,'normalize':True},'creationWarnings':[]}
    design=DesignProfile(preserve_original_audio=False,normalize_audio=False)
    apply_design(plan,{},design.model_dump(mode='json',by_alias=True))
    assert plan['audioPlan']['enabled'] is False and plan['audioPlan']['normalize'] is False


def test_vertical_adaptation_requires_observed_croppability_and_reprojects_text():
    from app.services.creative_design import apply_design
    plan={'autopilotVersion':2,'fitMode':'contain','segments':[{'cropX':.5}],'creationWarnings':[],'hookText':'Scene'}
    gate={'framing':{'display_resolution':[1920,1080]},'croppability_score':90,
        'overlays':[{'bounding_box':[0,.08,.08,.15],'confidence':.95}]}
    apply_design(plan,gate,{'hookText':True})
    assert plan['fitMode']=='cover' and plan['hookText']=='Scene'
    assert plan['hookZone']=='top-center'
    unsafe={'autopilotVersion':2,'fitMode':'contain','creationWarnings':[]}
    apply_design(unsafe,{'framing':{'display_resolution':[1920,1080]},'croppability_score':20},{})
    assert unsafe['fitMode']=='contain'


async def test_generic_scheduler_entrypoint_rechecks_v2_automatic_qa(auth_client,monkeypatch):
    from test_autopilot_publishing import publication_fixture
    from app.services import autopilot_service,auto_creative_search
    from app.services.auto_creatives import require_flow_approval
    from app.db.models import StudioOutput,Video
    from app.core.errors import Invalid
    from unittest.mock import AsyncMock
    data=await publication_fixture(auth_client,monkeypatch)
    monkeypatch.setattr(autopilot_service,'automatic_blockers',AsyncMock(return_value=[]))
    gate=AsyncMock();monkeypatch.setattr(auto_creative_search,'require_gate',gate)
    async with SessionMaker() as s:
        item=await s.get(FlowItem,data['item']);item.data_json={**item.data_json,'approvalOrigin':'AUTO_QA'}
        item.qa_json={**item.qa_json,'status':'WARNINGS','warnings':['Source changed']}
        output=await s.get(StudioOutput,item.output_id);video=await s.get(Video,output.video_id)
        with pytest.raises(Invalid) as exc:await require_flow_approval(s,video,[data['account']])
        assert exc.value.code=='AUTO_QA_REQUIRED'
        assert gate.await_count==1 and gate.await_args.kwargs['auto'] is True
