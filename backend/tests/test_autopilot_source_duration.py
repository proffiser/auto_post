"""Reject unsuitable duration before paid checks; audio tails cannot pad source video."""
import subprocess
from uuid import UUID,uuid4
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from app.db.base import SessionMaker
from app.db.models import MediaAsset,CreativeCandidate
from app.db.auto_creative_models import CreativeFlow,FlowItem
from app.services import auto_creative_sources as sources,ffmpeg as ff
from app.services.creative_search import brief_for,metadata_rejection
from app.services.autopilot_config import update_state,configuration
from app.services.autopilot_orchestrator import job_failed
from app.services.storage import storage
from test_autopilot_contract import setup


async def test_selected_minimum_rejects_short_metadata_before_ai(auth_client,monkeypatch):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']));brief=brief_for(flow)
        candidate=CreativeCandidate(user_id=flow.user_id,provider='youtube',provider_reference_id='duration123',
            url='https://www.youtube.com/watch?v=duration123',title='Scenic source',duration_seconds=12)
        assert brief.min_duration_seconds==15
        assert metadata_rejection(candidate,brief)=='Не подходит длительность'
        cfg=configuration(flow).model_dump(mode='json',by_alias=True);cfg['minSeconds']=10
        update_state(flow,configuration=cfg)
        assert metadata_rejection(candidate,brief_for(flow)) is None


async def test_short_video_with_long_audio_has_precise_non_corruption_error():
    path=storage.path('fixtures/audio-tail-'+str(uuid4())+'.mp4');path.parent.mkdir(parents=True,exist_ok=True)
    subprocess.run([ff.ffmpeg_bin(),'-v','error','-f','lavfi','-i','testsrc2=size=128x224:rate=10:duration=4',
        '-f','lavfi','-i','sine=frequency=440:duration=20','-map','0:v','-map','1:a','-c:v','libx264',
        '-preset','ultrafast','-c:a','aac','-y',str(path)],check=True,capture_output=True,timeout=30)
    info=await ff.probe(path);assert info.duration>=19 and 3.9<=info.video_duration<=4.1
    asset=MediaAsset(user_id=uuid4(),type='video',status='ready',source_path=str(path.relative_to(storage.path(''))),
        filename='audio-tail.mp4',mime_type='video/mp4',size_bytes=path.stat().st_size)
    with pytest.raises(sources.SourceTooShort) as error:await sources.validate_file(asset,15)
    assert error.value.code=='SOURCE_TOO_SHORT' and '4.0' in str(error.value) and '15' in str(error.value)


async def test_short_source_is_skipped_without_repeated_download(auth_client,monkeypatch):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']));flow.status='ACTIVE'
        item=FlowItem(creative_flow_id=flow.id,kind='IDEA',stage='DOWNLOADING',dedup_key='too-short-source')
        session.add(item);await session.flush()
        await job_failed(session,flow,SimpleNamespace(stage='SOURCE_DOWNLOAD',error_code='SOURCE_TOO_SHORT'),item,'Short source')
        assert item.stage=='SKIPPED' and item.data_json['autopilotRetryAt'] is None
        assert flow.status=='ACTIVE'
