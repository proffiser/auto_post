"""Access challenges are exceptions, not permission to fake a source or retry forever."""
from datetime import timedelta
from threading import Event
from uuid import UUID
from types import SimpleNamespace
import pytest
from sqlalchemy import select
from app.db.base import SessionMaker
from app.db.models import CreativeCandidate,ImportJob,ImportStatus,utcnow
from app.db.auto_creative_models import CreativeFlow,FlowItem,CreativeFlowJob
from app.services.autopilot_config import state
from app.services.autopilot_exceptions import list_open
from app.services.autopilot_source_availability import defer_acquisition,provider_challenged,provider_recovered
from app.services.autopilot_orchestrator import job_failed
from test_autopilot_contract import setup
from test_autopilot_recovery import own_file


async def test_provider_cooldown_preserves_cached_files_and_needs_actual_fresh_success_to_clear(auth_client,monkeypatch):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']))
        asset,owned,source=await own_file(session,flow)
        candidate=CreativeCandidate(user_id=flow.user_id,provider='youtube',provider_reference_id='a'*11,
            url='https://www.youtube.com/watch?v='+'a'*11,title='Fixture',metadata_json={})
        session.add(candidate);await session.flush()
        await provider_challenged(session,flow);until=state(flow)['youtubeDownloadUnavailableUntil']
        await provider_challenged(session,flow)
        assert state(flow)['youtubeDownloadUnavailableUntil']==until
        assert await defer_acquisition(session,flow,candidate)
        assert not await defer_acquisition(session,flow,owned)
        imported=ImportJob(user_id=flow.user_id,source_type='external_provider',provider='youtube',source_url=candidate.url,
            status=ImportStatus.ready,media_asset_id=asset.id,finished_at=utcnow()-timedelta(days=1))
        session.add(imported);await session.flush()
        assert not await defer_acquisition(session,flow,candidate)
        await provider_recovered(session,flow,imported)
        assert state(flow)['youtubeDownloadUnavailableUntil']==until
        assert [e.error_code for e in await list_open(session,flow)]==['SOURCE_PROVIDER_ACCESS_REQUIRED']
        imported.finished_at=utcnow();await provider_recovered(session,flow,imported)
        assert state(flow)['youtubeDownloadUnavailableUntil'] is None
        assert not await list_open(session,flow)
        assert candidate.metadata_json=={},'A cache hit is not a rights grant'


@pytest.mark.parametrize('code',['YOUTUBE_AUTH_REQUIRED','YOUTUBE_PROVIDER_CHALLENGE','VIDEO_TOO_LONG',
    'SOURCE_PROXY_INVALID','SOURCE_PROXY_UNAVAILABLE'])
async def test_nontransient_source_is_skipped_without_a_retry_storm(auth_client,monkeypatch,code):
    _,data=await setup(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,UUID(data['id']));flow.status='ACTIVE'
        candidate=CreativeCandidate(user_id=flow.user_id,provider='youtube',provider_reference_id='b'*11,
            url='https://www.youtube.com/watch?v='+'b'*11,title='Fixture',metadata_json={})
        session.add(candidate);await session.flush()
        item=FlowItem(creative_flow_id=flow.id,candidate_id=candidate.id,dedup_key='source-fixture',kind='IDEA',stage='CHECKING')
        session.add(item);await session.flush()
        job=CreativeFlowJob(creative_flow_id=flow.id,entity_id=item.id,stage='VIDEO_ANALYSIS',status='FAILED',
            key='source-error-fixture',error_code=code)
        session.add(job);await session.flush()
        await job_failed(session,flow,job,item,'Source fixture failure')
        assert item.stage=='SKIPPED' and not item.data_json['autopilotRetryAt']
        assert flow.status=='ACTIVE' and flow.last_error is None
        exceptions=await list_open(session,flow)
        assert [e.error_code for e in exceptions]==(['SOURCE_PROVIDER_ACCESS_REQUIRED'] if code in {
            'YOUTUBE_PROVIDER_CHALLENGE','SOURCE_PROXY_INVALID','SOURCE_PROXY_UNAVAILABLE'} else [])
        if code.startswith('SOURCE_PROXY_'):
            assert state(flow)['youtubeDownloadUnavailableUntil']
            assert await defer_acquisition(session,flow,candidate)
            assert 'YouTube временно ограничил' not in exceptions[0].user_message


@pytest.mark.parametrize('message,code',[("Sign in to confirm you're not a bot",'YOUTUBE_PROVIDER_CHALLENGE'),
    ('Private video. Sign in','YOUTUBE_AUTH_REQUIRED')])
def test_downloader_classifies_access_error_without_leaking_provider_response(tmp_path,monkeypatch,message,code):
    import yt_dlp
    from yt_dlp.utils import DownloadError
    from app.services import mining_download
    from app.services.studio_import_http import ImportDownloadError
    class Downloader:
        def __init__(self,*args,**kwargs):pass
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def extract_info(self,*args,**kwargs):raise DownloadError(message+' token=secret-fixture')
    monkeypatch.setattr(yt_dlp,'YoutubeDL',Downloader)
    monkeypatch.setattr(mining_download.shutil,'disk_usage',lambda _:SimpleNamespace(free=10**14))
    with pytest.raises(ImportDownloadError) as caught:
        mining_download.download_youtube('https://www.youtube.com/watch?v='+'a'*11,tmp_path/'source.mp4',Event(),lambda *args:None)
    assert caught.value.code==code and 'secret-fixture' not in str(caught.value)
