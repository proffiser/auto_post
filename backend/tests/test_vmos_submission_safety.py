from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import httpx
import asyncio
import pytest

from app.db.base import SessionMaker
from app.db.models import Account, VmosTask
from app.services import vmos_publisher
from app.services.vmos_cloud import VMOSCloudClient, VMOSCloudError, VMOSScreenUnavailable
from app.services.vmos_phone_tiktok import PhoneSubmissionIncomplete, TikTokPhone
from app.services.vmos_screen import PhoneScreen, ScreenLine


@pytest.mark.parametrize('failure', ['timeout', '503'])
async def test_transient_screenshot_failure_retries_only_fresh_reads(monkeypatch, failure):
    from app.core.config import settings
    monkeypatch.setattr(settings, 'vmos_screenshot_fallback_enabled', False)
    requests = []
    original = httpx.AsyncClient
    def handle(request):
        requests.append(request)
        if len(requests) == 1:
            if failure == 'timeout':
                raise httpx.ReadTimeout('signed URL must not escape', request=request)
            return httpx.Response(503)
        return httpx.Response(200, content=b'\xff\xd8\xffpicture')
    async with VMOSCloudClient('synthetic', 'synthetic') as client:
        post = AsyncMock(return_value=[{'padCode': 'PAD', 'success': True,
            'url': 'https://screen.armcloud.net/api/agent/pad/screenshot?token=synthetic'}])
        monkeypatch.setattr(client, 'post', post)
        monkeypatch.setattr('app.services.vmos_cloud.httpx.AsyncClient',
                            lambda **kw: original(**kw, transport=httpx.MockTransport(handle)))
        monkeypatch.setattr('app.services.vmos_cloud.asyncio.sleep', AsyncMock())
        assert await client.screenshot('PAD') == b'\xff\xd8\xffpicture'
        assert post.await_count == 2 and len(requests) == 2
        assert requests[0].url.params['cb'] != requests[1].url.params['cb']
        assert all(call.args[0].endswith('getLongGenerateUrl') for call in post.await_args_list)


async def test_screenshot_retry_budget_is_finite_and_errors_hide_signed_url(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, 'vmos_screenshot_fallback_enabled', False)
    original = httpx.AsyncClient
    def offline(request):raise httpx.ReadTimeout('https://private.example/secret', request=request)
    async with VMOSCloudClient('synthetic', 'synthetic') as client:
        post = AsyncMock(return_value=[{'padCode': 'PAD', 'success': True,
            'url': 'https://screen.armcloud.net/api/agent/pad/screenshot?token=synthetic'}])
        monkeypatch.setattr(client, 'post', post)
        monkeypatch.setattr('app.services.vmos_cloud.httpx.AsyncClient',
                            lambda **kw: original(**kw, transport=httpx.MockTransport(offline)))
        monkeypatch.setattr('app.services.vmos_cloud.asyncio.sleep', AsyncMock())
        with pytest.raises(VMOSCloudError) as caught:await client.screenshot('PAD')
        assert post.await_count == 3 and 'secret' not in str(caught.value)


def form():
    return PhoneScreen((ScreenLine('Эту публикацию могут просматривать все', 100, 900, 950, 1000),))


async def test_unchanged_publish_form_is_not_acceptance_and_never_navigates_away(monkeypatch):
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock()), 'PAD', 'account')
    read = AsyncMock(return_value=form())
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', read)
    monkeypatch.setattr('app.services.vmos_phone_tiktok.asyncio.sleep', AsyncMock())
    phone.profile.back = AsyncMock();phone._tap = AsyncMock()
    with pytest.raises(PhoneSubmissionIncomplete):await phone._complete_publish_confirmations()
    assert read.await_count == 12
    phone.profile.back.assert_not_awaited();phone._tap.assert_not_awaited()
    assert not phone.phone_review_proof.get('submit_completed')


async def test_unknown_post_tap_screen_is_not_submission_success(monkeypatch):
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock()), 'PAD', 'account')
    read = AsyncMock(return_value=PhoneScreen(()))
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', read)
    monkeypatch.setattr('app.services.vmos_phone_tiktok.asyncio.sleep', AsyncMock())
    phone._tap = AsyncMock();phone.profile.back = AsyncMock()
    with pytest.raises(PhoneSubmissionIncomplete):await phone._complete_publish_confirmations()
    assert read.await_count == 12
    phone._tap.assert_not_awaited();phone.profile.back.assert_not_awaited()


async def test_post_tap_transition_waits_for_observed_feed_without_resubmitting(monkeypatch):
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock()), 'PAD', 'account')
    feed = PhoneScreen((ScreenLine('Friends',400,110,700,200),
        ScreenLine('Home',30,2280,200,2360),ScreenLine('Inbox',600,2280,800,2360),
        ScreenLine('Profile',850,2280,1070,2360)))
    read = AsyncMock(side_effect=[PhoneScreen(())]*4+[feed])
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', read)
    monkeypatch.setattr('app.services.vmos_phone_tiktok.asyncio.sleep', AsyncMock())
    phone._tap = AsyncMock();phone.profile.back = AsyncMock()
    await phone._complete_publish_confirmations()
    assert read.await_count == 5
    phone._tap.assert_not_awaited();phone.profile.back.assert_not_awaited()


async def test_submit_intent_is_persisted_before_tap_and_incomplete_form_is_not_retried(monkeypatch):
    events = []
    async def progress(phase, proof):events.append(('checkpoint', phase, dict(proof)))
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock()), 'PAD', 'account', on_publish_progress=progress)
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', AsyncMock(return_value=PhoneScreen(())))
    for name in ('_verify_video_in_gallery','_open_create_camera','_foreground',
                 '_open_gallery_from_camera','_advance_to_publish_form'):
        monkeypatch.setattr(phone, name, AsyncMock())
    phone.verify_account = AsyncMock(return_value=False)
    phone._find = AsyncMock(return_value=None)
    phone._find_any = AsyncMock(return_value=object())
    phone._publish_button = AsyncMock(return_value=(870, 115))
    phone._handle_ad_disclosure = AsyncMock(return_value=False)
    phone._confirm_inline_music_rights = AsyncMock()
    phone._complete_publish_confirmations = AsyncMock(side_effect=PhoneSubmissionIncomplete('form remains'))
    phone._wait_for_public_url = AsyncMock()
    async def tap(x, y, **kw):events.append(('tap', (x, y)))
    phone._tap = tap
    with pytest.raises(PhoneSubmissionIncomplete):await phone.publish(filename='autopost-12-345.mp4', caption='')
    intent = next(i for i,e in enumerate(events) if e[:2] == ('checkpoint','submit_intent'))
    taps = [i for i,e in enumerate(events) if e == ('tap',(870,115))]
    assert len(taps) == 1 and intent < taps[0]
    assert phone.phone_review_proof['submit_intent'] is True
    assert phone.phone_review_proof['publish_tap_acknowledged'] is True
    assert not phone.phone_review_proof.get('submit_completed')
    phone._wait_for_public_url.assert_not_awaited()
    assert phone._foreground.await_count == 1  # Before selecting media, never after the incomplete submit.


async def test_publish_progress_survives_without_candidate_url(auth_client):
    response = await auth_client.post('/accounts', json={'platform':'tiktok', 'username':'checkpoint_qa',
        'password':'Synthetic', 'publishVia':'browser', 'vmosPadCode':'PAD'})
    aid = UUID(response.json()['id'])
    async with SessionMaker() as s:
        account = await s.get(Account, aid)
        phone = TikTokPhone(object(), 'PAD', 'checkpoint_qa')
        phone.phone_review_proof = {'source_sha256':'a'*64, 'submit_intent':True}
        evidence = vmos_publisher._phone_evidence(phone, account, SimpleNamespace(id=12))
        assert 'candidate_url' not in evidence
        s.add(VmosTask(id=-222, account_id=aid, pad_code='PAD', operation='publish_direct', status='processing'))
        await s.commit()
    await vmos_publisher._record_publish_progress(-222, 'submit_intent', evidence)
    async with SessionMaker() as s:
        task = await s.get(VmosTask,-222)
        assert task.phase == 'submit_intent'
        assert task.result_json['phone_review_proof']['source_id'] == '12'
        assert task.result_json['phone_review_proof']['submit_intent'] is True
        assert task.result_json['progress_history'][0]['phase'] == 'submit_intent'
        task.status='uncertain';await s.commit()
    with pytest.raises(VMOSCloudError):
        await vmos_publisher._record_publish_progress(-222,'submission_accepted', evidence)


@pytest.mark.parametrize('network_error', [False, True, 'screen_unavailable', 'intent_only', 'posting_restricted'])
async def test_publisher_keeps_incomplete_proof_without_url_and_never_uploads_twice(auth_client, monkeypatch, tmp_path, network_error):
    from contextlib import asynccontextmanager
    from sqlalchemy import select
    from app.core.config import settings
    from app.db.models import Platform, Post
    from app.services.publisher import Account as Credentials, PublishError, ErrorKind
    from tests.test_posting import prepare, publisher_returning

    _, aid, pid = await prepare(auth_client, monkeypatch, publisher_returning())
    async with SessionMaker() as s:
        account=await s.get(Account,UUID(aid))
        account.platform=Platform.tiktok;account.vmos_pad_code='PAD'
        await s.commit()
    monkeypatch.setattr(settings,'vmos_publishing_enabled',True)
    monkeypatch.setattr(settings,'vmos_transfer_base_url','https://test.example')
    monkeypatch.setattr(vmos_publisher.vmos_tasks,'has_current_login',AsyncMock(return_value=True))
    monkeypatch.setattr(vmos_publisher,'is_mp4_video',AsyncMock(return_value=True))
    monkeypatch.setattr(vmos_publisher,'_verify_phone_before_transfer',AsyncMock())
    client=SimpleNamespace(phone_command=AsyncMock(return_value=''),push_video_url=AsyncMock())
    @asynccontextmanager
    async def connection():yield client
    monkeypatch.setattr(vmos_publisher.vmos_tiktok,'client',connection)
    class IncompletePhone(TikTokPhone):
        async def publish(self, **kwargs):
            await self._publish_checkpoint('form_ready', source_selected=network_error != 'intent_only', source_sha256='a'*64)
            await self._publish_checkpoint('submit_intent', submit_intent=True)
            if network_error == 'posting_restricted':
                self.phone_review_proof['platform_posting_restricted']=True
                raise PhoneSubmissionIncomplete('temporarily prevented from posting')
            if network_error in ('screen_unavailable', 'intent_only'):raise VMOSScreenUnavailable()
            if network_error:raise VMOSCloudError('screen offline https://provider.example/?token=private-do-not-store')
            raise PhoneSubmissionIncomplete('form remains open')
    monkeypatch.setattr(vmos_publisher,'TikTokPhone',IncompletePhone)
    video=tmp_path/'source.mp4';video.write_bytes(b'synthetic media')
    creds=Credentials(id=aid,login='synthetic',password='',vmos_pad_code='PAD',post_id=int(pid))
    if network_error == 'posting_restricted':
        with pytest.raises(PublishError) as caught:await vmos_publisher.publish(creds,video,'caption')
        assert caught.value.kind is ErrorKind.challenge
    else:
        result,_=await vmos_publisher.publish(creds,video,'caption')
        assert result.ждёт_проверки and result.post_url is None
    async with SessionMaker() as s:
        task=await s.scalar(select(VmosTask).where(VmosTask.post_id==int(pid)))
        assert task.status==('failed' if network_error=='posting_restricted' else 'uncertain')
        assert task.error_code==('ACCOUNT_POSTING_RESTRICTED' if network_error=='posting_restricted' else 'SUBMISSION_INCOMPLETE')
        assert task.phase=='submit_intent'
        assert [row['phase'] for row in task.result_json['progress_history']] == [
            'checking_phone','transferring_source','form_ready','submit_intent']
        proof=task.result_json['phone_review_proof']
        assert proof['source_id']==str((await s.get(Post,int(pid))).video_id)
        assert proof['account_id']==aid and proof['submit_intent'] is True
        assert 'candidate_url' not in task.result_json
        if network_error and network_error != 'posting_restricted':
            assert task.result_json['failure_details'] == {
                'phase': 'submit_intent', 'error_type': 'VMOSScreenUnavailable' if isinstance(network_error,str) else 'VMOSCloudError'}
            assert 'private-do-not-store' not in str(task.result_json)
    await vmos_publisher.publish(creds,video,'caption')
    client.push_video_url.assert_awaited_once()


async def test_worker_restart_retains_submit_intent_and_requires_review(auth_client):
    from app.services import vmos_tasks
    response=await auth_client.post('/accounts',json={'platform':'tiktok','username':'restart_submission_qa',
        'password':'Synthetic','publishVia':'browser','vmosPadCode':'PAD'})
    async with SessionMaker() as s:
        s.add(VmosTask(id=-333,account_id=UUID(response.json()['id']),pad_code='PAD',
            operation='publish_direct',status='processing',phase='submit_intent',
            created_at=datetime.now(UTC)-timedelta(minutes=30),
            result_json={'phone_review_proof':{'submit_intent':True,'source_selected':True}}))
        await s.commit()
    await vmos_tasks.scan_pending()
    async with SessionMaker() as s:
        task=await s.get(VmosTask,-333)
        assert task.status=='uncertain' and task.error_code=='SUBMISSION_INCOMPLETE'
        assert task.phase=='submit_intent' and task.result_json['phone_review_proof']['submit_intent'] is True


async def test_reservation_race_does_not_spend_last_attempt_or_compress_queue(auth_client,monkeypatch):
    from app.db.models import Post,PostStatus,PublishVia
    from app.services import posting
    from tests.test_posting import prepare,publisher_returning
    _,aid,pid=await prepare(auth_client,monkeypatch,publisher_returning())
    async with SessionMaker() as s:
        a=await s.get(Account,UUID(aid));a.publish_via=PublishVia.vmos
        p=await s.get(Post,int(pid));p.status=PostStatus.publishing;p.attempts=3;p.external_ref='vmos:dispatching'
        later=Post(account_id=a.id,video_id=p.video_id,status=PostStatus.scheduled,
                   scheduled_time=p.scheduled_time+timedelta(hours=2,minutes=7))
        s.add(later);await s.commit();later_id=later.id;owner=a.user_id
        original_time=p.scheduled_time
    await posting._handle_error(int(pid),UUID(aid),owner,vmos_publisher.PhoneBusyDeferred(),3)
    async with SessionMaker() as s:
        p=await s.get(Post,int(pid));later=await s.get(Post,later_id)
        assert p.status is PostStatus.scheduled and p.attempts==2 and p.external_ref is None
        assert (later.scheduled_time-p.scheduled_time)==timedelta(hours=2,minutes=7)
        assert p.scheduled_time.replace(tzinfo=UTC)==original_time.replace(tzinfo=UTC)
        assert 'занят' in p.error_message and not (p.stats_json or {}).get('phone_connectivity')
        p.status=PostStatus.publishing;p.attempts=3
        await s.commit()
    await posting._handle_error(int(pid),UUID(aid),owner,vmos_publisher.PhoneBusyDeferred(),3)
    async with SessionMaker() as s:
        p=await s.get(Post,int(pid));later=await s.get(Post,later_id)
        assert p.scheduled_time.replace(tzinfo=UTC)==original_time.replace(tzinfo=UTC)
        assert later.scheduled_time-p.scheduled_time==timedelta(hours=2,minutes=7)
        assert p.attempts==2


async def test_moderate_source_uses_vendor_storage_before_phone_download():
    from pathlib import Path
    client=SimpleNamespace(upload_file=AsyncMock(return_value='https://storage.example/checked.mp4'),
                           push_video_url=AsyncMock())
    video=Path('fixture.mp4');name='autopost-12-34.mp4';size=27*1024*1024;digest='a'*64
    await vmos_publisher._transfer_source(client,'PAD',video,'https://origin.example/temporary',name,size,digest)
    client.upload_file.assert_awaited_once_with(video,filename=name)
    client.push_video_url.assert_awaited_once_with('PAD','https://storage.example/checked.mp4',name,
                                                  expected_size=size,expected_sha256=digest)


@pytest.mark.parametrize('selected_video',[False,True])
async def test_cancelled_link_read_does_not_keep_navigating_on_phone(monkeypatch,selected_video):
    phone=TikTokPhone(SimpleNamespace(screenshot=AsyncMock(),phone_command=AsyncMock()),'PAD','account')
    frames=[PhoneScreen((ScreenLine('@account',30,1200,300,1250),)),
            PhoneScreen((ScreenLine('Copy link',40,1970,190,2020),)),PhoneScreen(()),
            PhoneScreen((ScreenLine('Search',730,110,1000,155),))]
    waiting=asyncio.Event();calls=[]
    async def read(*args):
        calls.append(1)
        if len(calls)<=len(frames):return frames[len(calls)-1]
        waiting.set();await asyncio.Event().wait()
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen',read)
    monkeypatch.setattr(PhoneScreen,'video_menu_y',lambda self:1800)
    phone._tap=AsyncMock();phone._native_copied_link=AsyncMock(return_value=None);phone.profile.back=AsyncMock()
    task=asyncio.create_task(phone._share_url(datetime.now(UTC),selected_video=selected_video))
    await asyncio.wait_for(waiting.wait(),timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):await task
    assert len(calls)==5
    phone.profile.back.assert_not_awaited()
