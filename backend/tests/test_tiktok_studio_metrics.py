from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, func

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import Account, Post, PostMetricSnapshot, VmosTask
from app.services import stats, tiktok_studio_metrics as studio, web_metrics
from tests.test_web_metrics import fixture_account

VIDEO_ID = '7700000000000000001'


def session_state():
    return {'cookies': [{'name': 'sessionid', 'value': 'private-cookie-value',
                         'domain': '.tiktok.com', 'path': '/',
                         'expires': (datetime.now(UTC)+timedelta(hours=1)).timestamp()}]}


def test_encrypted_session_is_bound_to_owner_and_account():
    account = SimpleNamespace(id=uuid4(), user_id=uuid4(), login='owner', session_data={'legacy': True})
    studio.save_session(account, session_state(), verified_video_ids=[VIDEO_ID])
    assert account.session_data['legacy'] is True
    assert 'private-cookie-value' not in repr(account.session_data)
    assert studio.load_session(account)['cookies'][0]['value'] == 'private-cookie-value'
    for field in ('id', 'user_id', 'login'):
        other = SimpleNamespace(**vars(account))
        setattr(other, field, 'another-owner' if field == 'login' else uuid4())
        with pytest.raises(studio.StudioSessionError, match='OWNER_MISMATCH'):
            studio.load_session(other)


def test_session_needs_tiktok_cookie_and_exact_video_proof():
    account = SimpleNamespace(id=uuid4(), user_id=uuid4(), login='owner', session_data=None)
    with pytest.raises(studio.StudioSessionError, match='PROOF_REQUIRED'):
        studio.save_session(account, session_state(), verified_video_ids=[])
    state = session_state(); state['cookies'][0]['domain'] = 'tiktok.com.evil.example'
    with pytest.raises(studio.StudioSessionError, match='EXPIRED'):
        studio.save_session(account, state, verified_video_ids=[VIDEO_ID])
    state = session_state(); state['cookies'][0]['expires'] = 1
    with pytest.raises(studio.StudioSessionError, match='EXPIRED'):
        studio.save_session(account, state, verified_video_ids=[VIDEO_ID])


@pytest.mark.parametrize('proxy', [None, 'http://proxy.example:8000'])
def test_reader_prepares_proxy_before_studio_without_password_login(monkeypatch, proxy):
    from app.services import tiktok_publisher
    calls = []
    class Reader:
        def __init__(self, account):
            self.page = SimpleNamespace(goto=lambda url, **kwargs: calls.append(('transport', url)))
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def login(self): calls.append(('saved_cookie_check', None))
        def read_studio_stats(self):
            calls.append(('studio', None))
            return [{'item_id': VIDEO_ID, 'views': 23}]
        def session_state(self): return session_state()
    monkeypatch.setattr(tiktok_publisher, 'TikTokPublisher', Reader)
    items, state = tiktok_publisher.collect_studio_stats_sync(SimpleNamespace(proxy=proxy))
    assert items[0]['views'] == 23 and state['cookies']
    assert calls == ([('transport', 'http://example.com/')] if proxy else []) + [
        ('saved_cookie_check', None), ('studio', None)]


def test_proxy_preparation_failure_never_leaks_transport_credentials(monkeypatch):
    from app.services import tiktok_publisher
    from playwright.sync_api import Error
    class Reader:
        def __init__(self, account): self.page = self
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def goto(self, *_args, **_kwargs): raise Error('private-proxy-credential')
        def login(self): pytest.fail('Must not start auth after transport failure')
    monkeypatch.setattr(tiktok_publisher, 'TikTokPublisher', Reader)
    with pytest.raises(tiktok_publisher.PublishError) as captured:
        tiktok_publisher.collect_studio_stats_sync(SimpleNamespace(proxy='http://proxy.example:8000'))
    assert 'private-proxy-credential' not in str(captured.value)


@pytest.mark.parametrize('reference,url,expected', [
    ('vmos:-123', f'https://www.tiktok.com/@owner/video/{VIDEO_ID}', True),
    (VIDEO_ID, f'https://www.tiktok.com/@owner/video/{VIDEO_ID}', True),
    ('7700000000000000002', f'https://www.tiktok.com/@owner/video/{VIDEO_ID}', False),
    ('vmos:-123', f'https://evil.example/@owner/video/{VIDEO_ID}', False),
    ('vmos:-123', None, False),
])
def test_transport_ref_never_replaces_media_identity(reference, url, expected):
    post = SimpleNamespace(id=1, external_ref=reference, post_url=url, actual_time=datetime.now(UTC))
    item = {'item_id': VIDEO_ID, 'post_time': int(post.actual_time.timestamp())}
    assert bool(stats.match_tiktok_items([post], [item])) is expected
    assert post.external_ref == reference


@pytest.fixture(autouse=True)
def web_mode(monkeypatch):
    monkeypatch.setattr(settings, 'stats_phone_fallback_enabled', False)
    monkeypatch.setattr(settings, 'monitoring_enabled', True)


async def attach_session(aid):
    async with SessionMaker() as s:
        account = await s.get(Account, UUID(aid))
        studio.save_session(account, session_state(), verified_video_ids=[VIDEO_ID])
        post = await s.scalar(select(Post).where(Post.account_id == account.id))
        post.external_ref = 'vmos:-999'
        await s.commit()


@pytest.mark.parametrize('result', ['success', 'wrong_video', 'expired', 'error'])
async def test_authorized_metrics_preserve_phone_binding_and_publication(auth_client, monkeypatch, result):
    aid, pid, scheduled = await fixture_account(auth_client)
    await attach_session(aid)
    async with SessionMaker() as s:
        a = await s.get(Account, UUID(aid)); p = await s.get(Post, pid)
        before = a.status, a.publish_via, a.vmos_pad_code, a.vmos_android_user_id, p.external_ref, p.actual_time
        if result == 'expired':
            a.session_data = {studio.SESSION_KEY: {'ciphertext': 'bad-encrypted-state'}}
            await s.commit()
    async def collect(reader):
        assert reader.id == 'studio-metrics-'+aid and reader.password == '' and reader.totp_secret is None
        assert reader.session_data['cookies'][0]['value'] == 'private-cookie-value'
        if result == 'error':
            raise RuntimeError('credential-bearing error must not be exposed')
        item = {'item_id': VIDEO_ID if result != 'wrong_video' else '7700000000000000002',
                'post_time': int(datetime.now(UTC).timestamp()), 'views': 172, 'likes': 4, 'comments': 0, 'shares': 2}
        return [item], session_state()
    collector = AsyncMock(side_effect=collect)
    monkeypatch.setattr(stats.tiktok_publisher, 'collect_studio_stats', collector)
    public = AsyncMock(side_effect=AssertionError('authorized source must not open a guest reader'))
    monkeypatch.setattr(web_metrics, 'collect', public)
    monkeypatch.setattr(stats.tiktok_publisher, 'public_video_stats', lambda *_: pytest.fail('guest HTTP read'))
    phone = AsyncMock(side_effect=AssertionError('phone must remain untouched'))
    monkeypatch.setattr(stats, 'collect_phone_metrics', phone)
    await stats.collect_account_stats(aid)
    async with SessionMaker() as s:
        a = await s.get(Account, UUID(aid)); p = await s.get(Post, pid)
        assert (a.status, a.publish_via, a.vmos_pad_code, a.vmos_android_user_id, p.external_ref, p.actual_time) == before
        assert p.status.value == 'published' and p.scheduled_time == scheduled
        assert p.stats_json['publication_confirmation']['state'] == 'verified_phone'
        assert (await s.get(VmosTask, -801)).status == 'processing'
        if result == 'success':
            assert {k:p.stats_json[k] for k in stats.refresh.COUNTERS} == {'views':172,'likes':4,'comments':0,'shares':2}
            assert set(p.stats_json['metric_sources'].values()) == {'tiktok_studio'}
            assert await s.scalar(select(func.count()).select_from(PostMetricSnapshot)) == 1
        else:
            assert p.stats_json['views'] == 150 and not p.stats_json.get('collected_at')
            assert stats.refresh.lane_state(p, 'general')['status'] == 'UNAVAILABLE'
            assert 'credential-bearing' not in repr(p.stats_json)
    if result == 'expired': collector.assert_not_awaited()
    else: collector.assert_awaited_once()
    public.assert_not_awaited(); phone.assert_not_awaited()
