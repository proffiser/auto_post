"""Private source sessions must never be borrowed across owners or retried anonymously."""
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import select
import yt_dlp
from yt_dlp.utils import DownloadError

from app.core.config import settings
from app.core.crypto import encrypt
from app.db.base import SessionMaker
from app.db.models import User
from app.db.onboarding_models import CredentialSecret
from app.services import mining_download
from app.services.studio_import_http import ImportDownloadError
from app.services.youtube_source_connection import CONNECTION_KIND, YoutubeSourceConnection, for_owner


def profile(root, owner):
    result = root / str(owner) / 'profile'
    (result / 'Default').mkdir(parents=True)
    (result / 'Default' / 'Cookies').write_bytes(b'local-fixture')
    return result


async def test_source_connection_is_scoped_to_owner_and_does_not_select_phone_proxy(auth_client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, 'youtube_source_sessions_path', str(tmp_path))
    async with SessionMaker() as session:
        owner = await session.scalar(select(User.id))
        other = User(email='other-source-owner@example.invalid', password_hash='fixture')
        session.add(other)
        await session.flush()
        path = profile(tmp_path, owner)
        route = 'http://fixture:owner-source-marker@source.example:3128'
        session.add(CredentialSecret(user_id=owner, kind=CONNECTION_KIND,
            ciphertext=encrypt(json.dumps({'version': 1, 'enabled': True, 'proxy': route}))))
        await session.flush()
        assert await for_owner(session, other.id) is None
        connection = await for_owner(session, owner)
        assert connection.browser_profile == path.resolve()
        assert connection.proxy.get_secret_value() == route
        assert 'owner-source-marker' not in repr(connection)


@pytest.mark.parametrize('bad_profile', ['missing', 'directory-symlink', 'cookie-symlink', 'network-symlink'])
async def test_invalid_profile_blocks_instead_of_falling_back_to_anonymous(auth_client, tmp_path, monkeypatch, bad_profile):
    monkeypatch.setattr(settings, 'youtube_source_sessions_path', str(tmp_path))
    async with SessionMaker() as session:
        owner = await session.scalar(select(User.id))
        path = profile(tmp_path, owner)
        external = tmp_path / 'other-private-profile'
        external.mkdir()
        (external / 'Cookies').write_bytes(b'not-this-owners-session')
        if bad_profile == 'missing':
            (path / 'Default' / 'Cookies').unlink()
        elif bad_profile == 'directory-symlink':
            (path / 'Default' / 'Cookies').unlink()
            (path / 'Default').rmdir()
            (path / 'Default').symlink_to(external, target_is_directory=True)
        elif bad_profile == 'cookie-symlink':
            (path / 'Default' / 'Cookies').unlink()
            (path / 'Default' / 'Cookies').symlink_to(external / 'Cookies')
        else:
            (path / 'Default' / 'Cookies').unlink()
            (path / 'Default' / 'Network').symlink_to(external, target_is_directory=True)
        session.add(CredentialSecret(user_id=owner, kind=CONNECTION_KIND,
            ciphertext=encrypt(json.dumps({'version': 1, 'enabled': True, 'proxy': ''}))))
        await session.flush()
        with pytest.raises(ImportDownloadError) as error:
            await for_owner(session, owner)
        assert error.value.code == 'YOUTUBE_SOURCE_SESSION_UNAVAILABLE'
        assert str(external) not in str(error.value)


@pytest.mark.parametrize('expired', [False, True])
def test_downloader_uses_explicit_owner_connection_and_redacts_authentication_errors(tmp_path, monkeypatch, expired, capsys):
    route = 'socks5://fixture:owner-source-marker@source.example:1080'
    monkeypatch.setattr(settings, 'youtube_source_proxy_url', SecretStr('http://unrelated.example:3128'))
    monkeypatch.setattr(settings, 'proxy_list', 'http://phone-only.invalid:9191')
    monkeypatch.setattr(mining_download.shutil, 'disk_usage', lambda _: SimpleNamespace(free=10**14))
    monkeypatch.setattr(mining_download, 'ffmpeg_bin', lambda: 'ffmpeg')
    calls = []
    class Downloader:
        def __init__(self, options): self.options = options; calls.append(dict(options))
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def extract_info(self, *_, **__):
            if expired:
                raise DownloadError('Your cookies are no longer valid. '+route)
            Path(self.options['outtmpl'].replace('%(ext)s', 'mp4')).write_bytes(b'fixture')
            return {'duration': 20}
    monkeypatch.setattr(yt_dlp, 'YoutubeDL', Downloader)
    connection = YoutubeSourceConnection(tmp_path / 'private-profile', SecretStr(route))
    if expired:
        with pytest.raises(ImportDownloadError) as error:
            mining_download.download_youtube('https://youtu.be/WahyhcKbcpI', tmp_path/'source.mp4', threading.Event(), lambda *_:None, connection=connection)
        assert error.value.code == 'YOUTUBE_SOURCE_SESSION_EXPIRED'
        assert 'owner-source-marker' not in str(error.value)
    else:
        mining_download.download_youtube('https://youtu.be/WahyhcKbcpI', tmp_path/'source.mp4', threading.Event(), lambda *_:None, connection=connection)
    assert calls[0]['proxy'] == route
    assert calls[0]['cookiesfrombrowser'] == ('chrome', str(connection.browser_profile), None, None)
    assert calls[0]['ratelimit'] <= 1024*1024
    assert 'owner-source-marker' not in ''.join(capsys.readouterr())


async def test_expired_session_holds_discovery_without_retry_storm(auth_client, monkeypatch):
    from uuid import UUID
    from app.db.auto_creative_models import CreativeFlow, FlowItem, CreativeFlowJob
    from app.services.autopilot_orchestrator import job_failed
    from app.services.autopilot_source_availability import discovery_blocked
    from app.services.autopilot_config import state
    from test_autopilot_contract import setup
    from test_autopilot_recovery import own_file
    _, data = await setup(auth_client, monkeypatch)
    async with SessionMaker() as session:
        flow = await session.get(CreativeFlow, UUID(data['id']))
        flow.status = 'ACTIVE'
        _, candidate, source = await own_file(session, flow)
        item = FlowItem(creative_flow_id=flow.id, candidate_id=candidate.id, source_id=source.id,
            kind='IDEA', stage='CHECKING', dedup_key='session-expired-fixture')
        session.add(item)
        await session.flush()
        job = CreativeFlowJob(creative_flow_id=flow.id, entity_id=item.id, stage='VIDEO_ANALYSIS',
            status='FAILED', key='session-expired-fixture', error_code='YOUTUBE_SOURCE_SESSION_EXPIRED')
        session.add(job)
        await session.flush()
        await job_failed(session, flow, job, item, 'Session expired')
        assert item.stage == 'SKIPPED' and not item.data_json.get('autopilotRetryAt')
        assert await discovery_blocked(session, flow)
        assert flow.status == 'ACTIVE' and state(flow).get('youtubeDownloadUnavailableUntil')
