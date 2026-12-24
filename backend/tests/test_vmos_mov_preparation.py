"""Legacy ready MOVs must produce one valid shared MP4 without changing A/V packets."""
import json
import uuid
from datetime import UTC,datetime
from unittest.mock import AsyncMock
import pytest
from sqlalchemy import select
from app.db.base import SessionMaker
from app.db.models import User,Account,Video,VideoStatus,Post
from app.services import ffmpeg as ff
from app.services.storage import storage
from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_video import prepare_publication_mp4,is_mp4_video


async def legacy(auth_client):
    key=f'processed-videos/legacy-{uuid.uuid4().hex}.mov';path=storage.path(key)
    path.parent.mkdir(parents=True,exist_ok=True)
    await ff.run([ff.ffmpeg_bin(),'-v','error','-f','lavfi','-i','testsrc2=size=96x160:rate=10:duration=1',
        '-f','lavfi','-i','sine=frequency=440:duration=1','-c:v','libx264','-threads','1','-pix_fmt','yuv420p',
        '-c:a','aac','-f','mov',str(path)],what='mov-test')
    async with SessionMaker() as s:
        user=await s.scalar(select(User).where(User.email=='smm@example.com'))
        a=Account(user_id=user.id,login='mov_test',password_encrypted='test-placeholder')
        v=Video(user_id=user.id,name='Legacy MOV',source_path=key,processed_path=key,status=VideoStatus.ready)
        s.add_all([a,v]);await s.flush()
        p=Post(account_id=a.id,video_id=v.id,scheduled_time=datetime.now(UTC))
        s.add(p);await s.commit()
        return path,key,p.id,str(a.id),v.id


async def packets(path):
    data=await ff.run_capture([ff.ffmpeg_bin('ffprobe'),'-v','error','-show_packets','-show_data_hash','sha256',
        '-show_entries','packet=stream_index,data_hash','-of','json',str(path)],what='packet-hashes')
    return json.loads(data)['packets']


@pytest.mark.real_ffmpeg
async def test_mov_is_remuxed_once_with_identical_video_and_audio_packets(auth_client):
    original,key,pid,aid,vid=await legacy(auth_client)
    assert not await is_mp4_video(original)
    before=await packets(original)
    result=await prepare_publication_mp4(original,post_id=pid,account_id=aid)
    assert await is_mp4_video(result)
    assert await packets(result)==before
    assert original.is_file() and result!=original
    assert await prepare_publication_mp4(original,post_id=pid,account_id=aid)==result
    async with SessionMaker() as s:
        v=await s.get(Video,vid)
        assert storage.path(v.processed_path)==result
        assert v.structure_json['publication_media']['original_processed_path']==key
        assert v.status==VideoStatus.ready
    assert len(list(result.parent.glob('publication-*.mp4')))==1


@pytest.mark.real_ffmpeg
async def test_invalid_remux_output_never_replaces_ready_source(auth_client,monkeypatch):
    original,key,pid,aid,vid=await legacy(auth_client)
    previous=set(storage.path(f'processed-videos/{vid}').glob('publication-*.mp4'))
    async def bad_output(args,**kwargs):
        from pathlib import Path
        Path(args[-1]).write_bytes(b'not a video')
    monkeypatch.setattr(ff,'run',bad_output)
    with pytest.raises(VMOSCloudError):await prepare_publication_mp4(original,post_id=pid,account_id=aid)
    async with SessionMaker() as s:assert (await s.get(Video,vid)).processed_path==key
    assert original.is_file()
    assert set(storage.path(f'processed-videos/{vid}').glob('publication-*.mp4'))==previous


@pytest.mark.real_ffmpeg
async def test_wrong_account_cannot_change_a_shared_video(auth_client):
    original,key,pid,aid,vid=await legacy(auth_client)
    with pytest.raises(VMOSCloudError):await prepare_publication_mp4(original,post_id=pid,account_id=str(uuid.uuid4()))
    async with SessionMaker() as s:assert (await s.get(Video,vid)).processed_path==key
