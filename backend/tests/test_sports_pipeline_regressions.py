from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock
import threading
import pytest
from app.services import socks_relay
from app.services.socks_relay import SocksRelay,Upstream
from app.services.creative_content_type import ContentClassification
from app.services.cached_montage_planners import recover_plan
from app.services.creative_montage_strategies import finalize_genre_plans,MontagePlanningError
from app.services.creative_design import apply_design


def sports_evidence():
    scenes=[{'scene_id':i+1,'start':i*5.,'end':(i+1)*5.,'scene_type':'ACTION' if i%3<2 else 'PAYOFF',
        'classificationSource':'ai','confidence':.95,'summary':'Футбольная атака и гол',
        'score':.8,'payoff_score':.9 if i%3==2 else 0} for i in range(8)]
    classification=ContentClassification(content_type='SPORTS_ACTION',confidence=.95,audio_role='AMBIENCE',
        audio_role_confidence=.95,speech_essential=False,independent_scenes=False,
        important_scene_ids=[1,2,3],warnings=[],explanation='Observed football',episode_groups=[])
    features={'complete':False,'hasAudio':True,'phraseBoundaries':[0,40]}
    return scenes,classification,features


def sports_plan():
    scenes,c,f=sports_evidence()
    plan,_=recover_plan(scenes,c,f,[],40,asset_id='source',minimum=15,maximum=30)
    return plan,f


def test_continuous_observed_goal_survives_final_selection_without_forced_cuts_or_text():
    plan,features=sports_plan()
    accepted=finalize_genre_plans([plan],requested=3,duration=40,words=[],features=features,minimum=15,maximum=30)
    assert len(accepted)==1 and len(accepted[0]['segments'])==1
    assert accepted[0]['openingSceneEvidence']['observed'] and not accepted[0]['hookText']
    assert accepted[0]['audioPlan']['mode']=='SOURCE_BED'
    assert accepted[0]['creationWarnings']  # Uncertain audio/content is never invented as QA PASS.


def test_final_selection_retains_the_exact_timeline_refusal_for_cache_recovery():
    plan,features=sports_plan();plan['segments'].append(deepcopy(plan['segments'][0]))
    plan['duration']*=2
    with pytest.raises(MontagePlanningError) as caught:
        finalize_genre_plans([plan],requested=3,duration=40,words=[],features=features,minimum=15,maximum=30)
    report=caught.value.montage_diagnostics
    assert report['candidateCount']==1 and report['minimumSeconds']==15 and report['maximumSeconds']==30
    assert report['timelineRejections']['Один и тот же фрагмент повторяется во вступлении и основной части']==1


def test_continuous_goal_does_not_disable_previously_used_opening_detection():
    plan,features=sports_plan()
    with pytest.raises(MontagePlanningError) as caught:
        finalize_genre_plans([deepcopy(plan)],requested=1,duration=40,words=[],features=features,previous=[plan])
    assert caught.value.montage_diagnostics['timelineRejections']=={'План повторяет ранее созданный вариант':1}


def test_normal_sports_generation_keeps_real_scene_boundaries_for_diversity():
    from app.services.cached_montage_planners import genre_with_fallback
    scenes,c,features=sports_evidence()
    plans=genre_with_fallback(scenes,[],40,classification=c,features=features,count=3,minimum=15,maximum=30,
        asset_id='source',language='ru',platform='instagram',design={'captionStyle':'NONE'},speech_checked=True)
    selected=finalize_genre_plans(plans,requested=3,duration=40,words=[],features=features,minimum=15,maximum=30)
    assert len(selected)>=2
    for p in selected:
        assert not p['timelineQA']['errors']
        assert all(abs(a['end']-b['start'])<.001 for a,b in zip(p['segments'],p['segments'][1:]))


def test_high_crop_score_cannot_cut_the_receiver_out_of_a_sports_plan():
    plan,_=sports_plan()
    apply_design(plan,{'croppability_score':99,'framing':{'display_resolution':[1920,1080]}},
        {'hookText':False,'normalizeAudio':True,'preserveOriginalAudio':True})
    assert plan['fitMode']=='contain' and plan['fullFrameBackdrop'] and not plan['autoReframe']


def test_sports_endings_use_actual_camera_cuts_instead_of_synthetic_analysis_slices():
    from app.services.creative_diversity import scene_catalog
    from app.services.cached_montage_planners import genre_with_fallback
    raw=[{'start':a,'end':b} for a,b in [(0,7.84),(7.84,15.68),(15.68,23.52),(23.52,31.36),(31.36,40)]]
    catalog=scene_catalog(raw,[],40)
    for row in catalog:
        row.update(classificationSource='ai',confidence=.95,summary='Удар и гол',score=.8,scene_type='ACTION')
    _,c,features=sports_evidence()
    plans=genre_with_fallback(catalog,[],40,classification=c,features=features,count=3,minimum=15,maximum=30,
        asset_id='source',language='ru',platform='instagram',design={'captionStyle':'NONE'},speech_checked=True)
    cuts={0,7.84,15.68,23.52,31.36,40}
    assert plans
    for plan in plans:
        assert plan['segments'][0]['start'] in cuts and plan['segments'][-1]['end'] in cuts
        assert plan['sourceWindowEvidence']['endAtMeasuredCut']
        assert not plan['openingSceneEvidence'].get('observed') or plan['openingSceneEvidence']['confidence']>=.7
    for i,plan in enumerate(plans):
        a,b=plan['segments'][0]['start'],plan['segments'][-1]['end']
        for other in plans[i+1:]:
            overlap=max(0,min(b,other['segments'][-1]['end'])-max(a,other['segments'][0]['start']))
            assert overlap<=.25*min(plan['duration'],other['duration'])


def test_stopping_an_unstarted_relay_cannot_wait_for_serve_forever():
    relay=SocksRelay(SimpleNamespace());server=Mock()
    server.shutdown.side_effect=AssertionError('shutdown would wait forever for a server that never started')
    relay._server=server;relay._thread=threading.Thread(target=lambda:None)
    relay.stop();server.server_close.assert_called_once();server.shutdown.assert_not_called()
    assert relay._server is None and relay._thread is None
    relay.stop()


def test_relay_thread_start_failure_closes_the_socket_without_shutdown(monkeypatch):
    server=Mock();server.server_address=('127.0.0.1',1234)
    monkeypatch.setattr(socks_relay,'_RelayServer',lambda upstream:server)
    monkeypatch.setattr(threading.Thread,'start',Mock(side_effect=RuntimeError('cannot start new thread')))
    relay=SocksRelay(SimpleNamespace())
    with pytest.raises(RuntimeError,match='cannot start new thread'):relay.start()
    server.server_close.assert_called_once();server.shutdown.assert_not_called()
    assert relay._server is None and relay._thread is None


def test_a_running_relay_still_shuts_down_normally():
    relay=SocksRelay(SimpleNamespace(host='localhost',port=1));relay.start()
    thread=relay._thread
    relay.stop()
    assert not thread.is_alive() and relay._server is None


async def test_ready_recovery_can_wait_for_review_without_stopping_other_sources(auth_client,monkeypatch):
    from uuid import UUID
    from test_autopilot_contract import setup
    from app.db.base import SessionMaker
    from app.db.auto_creative_models import CreativeFlow,FlowItem
    from app.services.cache_recovery import release_finished_hold
    from app.services.autopilot_config import update_state,state
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']))
        one=FlowItem(creative_flow_id=flow.id,kind='IDEA',stage='RECOVERY_PREVIEW_READY',dedup_key='one')
        two=FlowItem(creative_flow_id=flow.id,kind='IDEA',stage='RECOVERING_FROM_CACHE',dedup_key='two')
        session.add_all([one,two]);await session.flush();update_state(flow,montageRecoveryHold=True)
        await release_finished_hold(session,flow,one)
        assert state(flow)['montageRecoveryHold'] and not one.approved_at
        two.stage='NEEDS_ATTENTION'
        await release_finished_hold(session,flow,two)
        assert not state(flow)['montageRecoveryHold'] and not one.approved_at
