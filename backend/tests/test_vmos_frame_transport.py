from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from io import BytesIO
import re
import shlex
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import httpx
from PIL import Image
import pytest
from sqlalchemy import select

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import Account, Post, PostStatus, PublishVia, Platform, VmosTask
from app.services import vmos_frames, vmos_publisher, posting
from app.services.vmos_cloud import VMOSCloudClient, VMOSCloudError, VMOSScreenUnavailable
from tests.test_posting import prepare, publisher_returning, schedule


def png():
    output = BytesIO()
    Image.new('RGB', (360, 800), 'blue').save(output, 'PNG')
    return output.getvalue()


async def test_callback_requires_pending_signed_nonce_and_is_one_use(client):
    request = vmos_frames.create_request('PAD')
    path = '/vmos/transfer/frame/' + request.nonce
    assert (await client.post(path, content=png())).status_code == 404
    headers = {'X-Vmos-Frame-Token': request.token}
    assert (await client.post(path, content=png(), headers=headers)).status_code == 204
    assert (request.directory/'frame.jpg').read_bytes().startswith(b'\xff\xd8\xff')
    assert (await client.post(path, content=png(), headers=headers)).status_code == 404
    vmos_frames.cleanup_directory(request.directory)
    assert not request.directory.exists()


@pytest.mark.parametrize('kind', ['expired', 'wrong_nonce', 'invalid', 'oversize', 'abandoned'])
async def test_callback_rejects_stale_or_invalid_frames(client, monkeypatch, kind):
    request = vmos_frames.create_request('PAD')
    token, nonce, data = request.token, request.nonce, png()
    if kind == 'expired':monkeypatch.setattr(vmos_frames.time, 'time', lambda: request.expires+1)
    if kind == 'wrong_nonce':nonce = 'a'*32
    if kind == 'invalid':data = b'\xff\xd8\xffbad'
    if kind == 'oversize':monkeypatch.setattr(vmos_frames, 'MAX_FRAME_BYTES', 100)
    if kind == 'abandoned':vmos_frames.cleanup_directory(request.directory)
    result = await client.post('/vmos/transfer/frame/'+nonce, content=data,
                               headers={'X-Vmos-Frame-Token':token})
    assert result.status_code == {'invalid':422, 'oversize':413}.get(kind, 404)
    assert not (request.directory/'frame.jpg').exists()
    vmos_frames.cleanup_directory(request.directory)


async def test_adb_capture_uploads_new_frame_and_removes_private_files(client, monkeypatch):
    monkeypatch.setattr(settings,'vmos_transfer_base_url','https://nerra.test')
    nonces = []
    async def command(pad, script, **kw):
        assert script.startswith('screencap -p | curl ') and '--data-binary @-' in script
        args = shlex.split(script)
        url = next(arg for arg in args if arg.startswith('https://'))
        nonce = url.rsplit('/',1)[1];nonces.append(nonce)
        token = next(arg.split(': ',1)[1] for arg in args if arg.startswith('X-Vmos-Frame-Token:'))
        response = await client.post('/vmos/transfer/frame/'+nonce, content=png(),
                                     headers={'X-Vmos-Frame-Token':token})
        assert response.status_code == 204
        return ''
    phone = SimpleNamespace(phone_command=command)
    for _ in range(2):
        frame = await vmos_frames.capture(phone,'PAD')
        with Image.open(BytesIO(frame)) as image:assert image.size == (1080,2400)
    assert len(set(nonces)) == 2
    assert all(not (vmos_frames.root()/nonce).exists() for nonce in nonces)


async def test_late_callback_cannot_revive_cancelled_capture(client, monkeypatch):
    request=vmos_frames.create_request('PAD')
    normalize=vmos_frames.normalize_frame
    def owner_cancelled(data):
        vmos_frames.cleanup_directory(request.directory)
        return normalize(data)
    monkeypatch.setattr(vmos_frames,'normalize_frame',owner_cancelled)
    response=await client.post('/vmos/transfer/frame/'+request.nonce,content=png(),
                                headers={'X-Vmos-Frame-Token':request.token})
    assert response.status_code==404 and not request.directory.exists()


@pytest.mark.parametrize('failure',['connect','http503','deadline'])
async def test_primary_outage_uses_independent_fresh_capture_and_circuit(monkeypatch, failure):
    monkeypatch.setattr(settings,'vmos_transfer_base_url','https://nerra.test')
    monkeypatch.setattr(settings,'vmos_screenshot_fallback_enabled',True)
    error = VMOSCloudError('safe');error.__cause__=httpx.ConnectTimeout('private signed URL')
    if failure=='http503':error=VMOSCloudError('VMOS HTTP 503')
    if failure=='deadline':error=TimeoutError()
    async with VMOSCloudClient('synthetic','synthetic') as client:
        primary = AsyncMock(side_effect=error)
        fallback = AsyncMock(side_effect=[b'first fresh frame',b'second fresh frame'])
        monkeypatch.setattr(client,'_screenshot_once',primary)
        monkeypatch.setattr(vmos_frames,'capture',fallback)
        assert await client.screenshot('PAD') == b'first fresh frame'
        assert await client.screenshot('PAD') == b'second fresh frame'
        primary.assert_awaited_once();assert fallback.await_count==2
        assert client.last_screenshot_info['channel']=='adb_https_callback'


@pytest.mark.parametrize('mac',['invalid','z'*64,'\u00e9'*64])
def test_malformed_callback_mac_is_rejected(mac):
    request=vmos_frames.create_request('PAD')
    try:assert vmos_frames.claim_request(request.nonce,f'{request.expires}.{mac}') is None
    finally:vmos_frames.cleanup_directory(request.directory)


async def test_total_outage_is_typed_and_unsafe_url_never_uses_fallback(monkeypatch):
    monkeypatch.setattr(settings,'vmos_transfer_base_url','https://nerra.test')
    monkeypatch.setattr(settings,'vmos_screenshot_fallback_enabled',True)
    fallback=AsyncMock(side_effect=ValueError('private token'))
    monkeypatch.setattr(vmos_frames,'capture',fallback)
    async with VMOSCloudClient('synthetic','synthetic') as client:
        error=VMOSCloudError('safe');error.__cause__=httpx.ConnectTimeout('private URL')
        monkeypatch.setattr(client,'_screenshot_once',AsyncMock(side_effect=error))
        with pytest.raises(VMOSScreenUnavailable) as result:await client.screenshot('PAD')
        assert 'private' not in str(result.value)
        fallback.reset_mock()
        monkeypatch.setattr(client,'_screenshot_once',AsyncMock(side_effect=VMOSCloudError('unsafe URL')))
        with pytest.raises(VMOSCloudError,match='unsafe'):await client.screenshot('OTHER')
        fallback.assert_not_awaited()


async def test_healthy_primary_does_not_start_phone_command(monkeypatch):
    monkeypatch.setattr(settings,'vmos_transfer_base_url','https://nerra.test')
    async with VMOSCloudClient('synthetic','synthetic') as client:
        monkeypatch.setattr(client,'_screenshot_once',AsyncMock(return_value=png()))
        fallback=AsyncMock();monkeypatch.setattr(vmos_frames,'capture',fallback)
        assert await client.screenshot('PAD')==png()
        fallback.assert_not_awaited()


async def test_primary_recovers_after_circuit_timeout(monkeypatch):
    monkeypatch.setattr(settings,'vmos_transfer_base_url','https://nerra.test')
    monkeypatch.setattr(settings,'vmos_screenshot_fallback_enabled',True)
    error=VMOSCloudError('safe');error.__cause__=httpx.ConnectTimeout('private URL')
    async with VMOSCloudClient('synthetic','synthetic') as client:
        primary=AsyncMock(side_effect=[error,png()]);fallback=AsyncMock(return_value=png())
        monkeypatch.setattr(client,'_screenshot_once',primary);monkeypatch.setattr(vmos_frames,'capture',fallback)
        await client.screenshot('PAD')
        client._screen_cooldowns['PAD']=0
        await client.screenshot('PAD')
        assert primary.await_count==2 and fallback.await_count==1
        assert client.last_screenshot_info['channel']=='vendor_https'


async def test_preflight_outage_does_not_upload_and_detaches_audited_task(auth_client, monkeypatch, tmp_path):
    from app.services.publisher import Account as Credentials
    _, aid, pid = await prepare(auth_client,monkeypatch,publisher_returning())
    async with SessionMaker() as s:
        account=await s.get(Account,UUID(aid));account.platform=Platform.tiktok;account.vmos_pad_code='PAD'
        await s.commit()
    monkeypatch.setattr(settings,'vmos_publishing_enabled',True)
    monkeypatch.setattr(settings,'vmos_transfer_base_url','https://nerra.test')
    monkeypatch.setattr(vmos_publisher.vmos_tasks,'has_current_login',AsyncMock(return_value=True))
    monkeypatch.setattr(vmos_publisher,'is_mp4_video',AsyncMock(return_value=True))
    monkeypatch.setattr(vmos_publisher,'_verify_phone_before_transfer',AsyncMock(side_effect=VMOSScreenUnavailable()))
    client=SimpleNamespace(push_video_url=AsyncMock(),phone_command=AsyncMock())
    @asynccontextmanager
    async def connection():yield client
    monkeypatch.setattr(vmos_publisher.vmos_tiktok,'client',connection)
    path=tmp_path/'source.mp4';path.write_bytes(b'synthetic')
    with pytest.raises(vmos_publisher.PhoneConnectionDeferred):
        await vmos_publisher.publish(Credentials(id=aid,login='qa',password='',vmos_pad_code='PAD',post_id=int(pid)),path,'caption')
    client.push_video_url.assert_not_awaited();client.phone_command.assert_not_awaited()
    async with SessionMaker() as s:
        task=await s.scalar(select(VmosTask))
        assert task.error_code=='SCREEN_UNAVAILABLE' and task.post_id is None
        assert task.phase=='checking_phone' and task.result_json['original_post_id']==int(pid)


async def test_network_wait_refunds_once_preserves_irregular_gaps_and_resumes(auth_client, monkeypatch):
    project, aid, pid = await prepare(auth_client,monkeypatch,publisher_returning())
    later_ids=[await schedule(auth_client,project,aid,minutes=n) for n in (46,123)]
    async with SessionMaker() as s:
        account=await s.get(Account,UUID(aid));account.publish_via=PublishVia.vmos;account.vmos_pad_code='PAD'
        # This case exercises a network outage after a successful login.
        # Keep the real login guard enabled and supply its ordinary evidence.
        s.add(VmosTask(id=-7653,account_id=account.id,pad_code='PAD',
                       operation='session_check',status='success',finished_at=datetime.now(UTC)))
        rows=[await s.get(Post,int(i)) for i in (pid,*later_ids)]
        gaps=[rows[i+1].scheduled_time-rows[i].scheduled_time for i in range(2)]
        await s.commit()
    async def unavailable(*args):raise vmos_publisher.PhoneConnectionDeferred()
    monkeypatch.setitem(posting.ПУБЛИКАТОРЫ,(PublishVia.vmos,Platform.instagram),unavailable)
    await posting.publish_post(int(pid))
    async with SessionMaker() as s:
        rows=[await s.get(Post,int(i)) for i in (pid,*later_ids)]
        assert rows[0].status==PostStatus.scheduled and rows[0].attempts==0 and rows[0].external_ref is None
        assert [rows[i+1].scheduled_time-rows[i].scheduled_time for i in range(2)]==gaps
        assert rows[0].stats_json['phone_connectivity']['failures']==1
        # Stale worker/errors cannot refund twice or shift a future post again.
        scheduled=rows[0].scheduled_time
        uid=(await s.get(Account,UUID(aid))).user_id
    await posting._handle_error(int(pid),UUID(aid),uid,vmos_publisher.PhoneConnectionDeferred(),1)
    await posting.publish_post(int(pid))
    async with SessionMaker() as s:
        first=await s.get(Post,int(pid));assert first.scheduled_time==scheduled and first.attempts==0
        shift=datetime.now(UTC)-timedelta(seconds=2)-first.scheduled_time.replace(tzinfo=UTC)
        for i in (pid,*later_ids):(await s.get(Post,int(i))).scheduled_time += shift
        await s.commit()
    publisher=publisher_returning()
    monkeypatch.setitem(posting.ПУБЛИКАТОРЫ,(PublishVia.vmos,Platform.instagram),publisher)
    await posting.publish_post(int(pid))
    async with SessionMaker() as s:
        rows=[await s.get(Post,int(i)) for i in (pid,*later_ids)]
        assert rows[0].status==PostStatus.published and rows[0].attempts==1
        assert rows[1].scheduled_time-rows[0].actual_time==gaps[0]
        assert rows[2].scheduled_time-rows[1].scheduled_time==gaps[1]
    assert len(publisher.calls)==1


async def test_shared_phone_outage_defers_other_account_without_attempt(auth_client, monkeypatch):
    from tests.test_posts import make_account
    project, aid, pid = await prepare(auth_client,monkeypatch,publisher_returning())
    other=await make_account(auth_client,'shared_phone_other')
    other_post=await schedule(auth_client,project,other)
    later=await schedule(auth_client,project,other,minutes=91)
    publisher=AsyncMock()
    monkeypatch.setitem(posting.ПУБЛИКАТОРЫ,(PublishVia.vmos,Platform.instagram),publisher)
    async with SessionMaker() as s:
        for account_id in (aid,other):
            account=await s.get(Account,UUID(account_id));account.publish_via=PublishVia.vmos;account.vmos_pad_code='PAD'
        first=await s.get(Post,int(other_post));second=await s.get(Post,int(later))
        gap=second.scheduled_time-first.scheduled_time
        s.add(VmosTask(id=-7654,account_id=UUID(aid),pad_code='PAD',operation='publish_direct',
                       status='failed',error_code='SCREEN_UNAVAILABLE',finished_at=datetime.now(UTC)))
        await s.commit()
    await posting.publish_post(int(other_post))
    publisher.assert_not_awaited()
    async with SessionMaker() as s:
        first=await s.get(Post,int(other_post));second=await s.get(Post,int(later))
        assert first.status==PostStatus.scheduled and first.attempts==0
        assert second.scheduled_time-first.scheduled_time==gap


async def test_deferred_error_with_attached_publish_task_requires_reconciliation(auth_client, monkeypatch):
    _,aid,pid=await prepare(auth_client,monkeypatch,publisher_returning())
    async with SessionMaker() as s:
        p=await s.get(Post,int(pid));p.status=PostStatus.publishing;p.attempts=1
        account=await s.get(Account,UUID(aid));uid=account.user_id
        s.add(VmosTask(id=-7655,account_id=account.id,post_id=p.id,pad_code='PAD',
                       operation='publish_direct',status='uncertain',phase='submit_intent',
                       result_json={'phone_review_proof':{'submit_intent':True}}))
        await s.commit()
    await posting._handle_error(int(pid),UUID(aid),uid,vmos_publisher.PhoneConnectionDeferred(),1)
    async with SessionMaker() as s:
        p=await s.get(Post,int(pid))
        assert p.status==PostStatus.pending_review and p.attempts==1
        assert p.external_ref=='vmos:-7655' and not (p.stats_json or {}).get('phone_connectivity')
