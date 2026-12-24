import pytest
from unittest.mock import AsyncMock
from sqlalchemy import select
from app.db.base import SessionMaker
from app.db.models import User,StudioMediaJob
from app.schemas.autopilot import DesignProfile
from app.services.creative_montage_strategies import plan_genre,MontagePlanningError
from test_autopilot_montage import scenes,classification,features


def test_missing_complete_episode_is_distinguished_from_timeline_damage():
    with pytest.raises(MontagePlanningError) as caught:
        plan_genre(scenes(90),[],90,classification=classification('REACTION_GAMEPLAY','AMBIENCE'),
                   features=features(90),count=3,minimum=15,maximum=45,
                   asset_id='source',language='ru',platform='instagram',
                   design=DesignProfile().model_dump(by_alias=True),speech_checked=True)
    assert caught.value.montage_diagnostics == {
        'contentType':'REACTION_GAMEPLAY','candidateCount':0,'minimumSeconds':15,
        'maximumSeconds':45,'timelineRejections':{},'reason':'NO_COMPLETE_WINDOW'}


def test_actual_word_cut_is_reported_without_creating_a_plan():
    catalog=scenes(30,6)
    observed=classification('REACTION_GAMEPLAY','DIALOGUE')
    observed.episode_groups=[[3,4,5]]
    words=[{'word':'unfinished','start':9.5,'end':10.5}]
    with pytest.raises(MontagePlanningError) as caught:
        plan_genre(catalog,words,30,classification=observed,features=features(30),
                   count=3,minimum=15,maximum=20,asset_id='source',language='ru',platform='instagram',
                   design=DesignProfile().model_dump(by_alias=True),speech_checked=True)
    assert caught.value.montage_diagnostics['candidateCount']==1
    assert caught.value.montage_diagnostics['timelineRejections']=={'Монтаж обрезает произнесённое слово':1}
    assert caught.value.montage_diagnostics['reason']=='TIMELINE_REJECTED'


async def test_worker_retains_planning_diagnostics_without_marking_job_ready(auth_client,monkeypatch):
    from app.services import studio_media
    error=MontagePlanningError(kind='MUSIC_PERFORMANCE',candidates=0,rejections={},minimum=15,maximum=45)
    monkeypatch.setattr(studio_media,'_creative_analysis',AsyncMock(side_effect=error))
    async with SessionMaker() as session:
        owner=await session.scalar(select(User))
        job=StudioMediaJob(user_id=owner.id,kind='creative_analysis',status='queued',payload_json={},
                           result_json={'processingStep':'VARIANT_PLANNING'})
        session.add(job);await session.commit();ident=job.id
    await studio_media.run_media_job(str(ident))
    async with SessionMaker() as session:
        saved=await session.get(StudioMediaJob,ident)
        assert saved.status=='failed' and saved.output_path is None
        assert saved.result_json['processingStep']=='VARIANT_PLANNING'
        assert saved.result_json['montageDiagnostics']==error.montage_diagnostics
        assert saved.error_message==str(error)
