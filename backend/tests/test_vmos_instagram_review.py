from datetime import UTC, datetime, timedelta
from io import BytesIO
from unittest.mock import AsyncMock

from PIL import Image
import pytest
from sqlalchemy import select

from app.db.base import SessionMaker
from app.db.models import Account, Platform, Post, PostStatus, VmosTask
from app.services import vmos_instagram_review as ig
from app.services import vmos_publication_review as review
from tests.test_vmos_publication_review import pending


def media_url(moment):
    number = (int(review._utc(moment).timestamp()*1000)-1314220021721) << 23
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    code = ""
    while number:
        code = alphabet[number % 64] + code
        number //= 64
    return "https://www.instagram.com/reel/" + code + "/"


@pytest.mark.parametrize('attribute',['text','content-desc'])
def test_owner_qr_menu_supports_text_and_accessibility_labels(attribute):
    nodes=[{attribute:value,'clickable':'true','enabled':'true'} for value in ('Архив','Редактировать','QR-код')]
    assert ig._owner_qr_action(nodes) is nodes[-1]
    assert ig._owner_qr_action(nodes[1:]) is None
    assert ig._owner_qr_action([*nodes,nodes[-1].copy()]) is None
    nodes[-1]['enabled']='false'
    assert ig._owner_qr_action(nodes) is None


@pytest.mark.parametrize('initial',['grid','menu','playing_feed','security_challenge'])
async def test_reader_recovers_owner_menu_and_reads_modern_text_qr(monkeypatch,initial):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    account=SimpleNamespace(login='fixture_owner',vmos_pad_code='PAD')
    prefix='com.instagram.android:id/';state={'screen':initial}
    tile={'resource-id':prefix+'image_button','content-desc':'Reels 1'}
    menu=[{'text':label,'clickable':'true','enabled':'true'} for label in ('Архив','Редактировать','QR-код')]
    option={'resource-id':prefix+'media_option_button'}
    async def nodes(*args):
        if state['screen'] in ('playing_feed','security_challenge'):
            raise ig.VMOSCloudError('Native hierarchy is unavailable')
        return {'grid':[tile],'menu':menu,'media':[{'resource-id':prefix+'row_feed_photo_profile_name','text':account.login},option],
            'qr':[{'resource-id':prefix+'qr_code'},{'text':'От @'+account.login}]}[state['screen']]
    class Phone:
        package_name='com.instagram.android';pad_code='PAD'
        async def _open_app(self):pass
        async def _back(self):state['screen']={'menu':'media','qr':'media','media':'grid'}[state['screen']]
    async def tap(phone,node):
        state['screen']='media' if node is tile else 'menu' if node is option else 'qr'
    async def ensure(phone):
        if state['screen']=='security_challenge':
            raise ig.InstagramSecurityChallenge()
        if state['screen']=='playing_feed':
            state['screen']='grid'
        assert state['screen']=='grid'
    vmos=SimpleNamespace(phone_command=AsyncMock(),screenshot=AsyncMock(return_value=b'qr'))
    @asynccontextmanager
    async def client():yield vmos
    monkeypatch.setattr(ig.vmos_tiktok,'client',client)
    monkeypatch.setattr(ig,'InstagramPhone',lambda *_args,**_kwargs:Phone())
    monkeypatch.setattr(ig,'account_app_options',lambda _: {})
    monkeypatch.setattr(ig,'read_native_profile_nodes',nodes)
    monkeypatch.setattr(ig,'_native_tap',tap)
    monkeypatch.setattr(ig,'_ensure_owner_profile',ensure)
    monkeypatch.setattr(ig.asyncio,'sleep',AsyncMock())
    now=datetime.now(UTC);url=media_url(now)
    monkeypatch.setattr(ig,'decode_media_qr',lambda _:url)
    if initial=='security_challenge':
        with pytest.raises(ig.InstagramSecurityChallenge):
            await ig.read_media_link(account,now-timedelta(seconds=10),now)
        assert state['screen']=='security_challenge'
    else:
        assert await ig.read_media_link(account,now-timedelta(seconds=10),now)==url
        assert state['screen']=='grid'


async def instagram_pending(client, monkeypatch):
    pid, aid, *_ = await pending(client, monkeypatch)
    async with SessionMaker() as s:
        p = await s.get(Post, pid)
        a = await s.get(Account, aid)
        a.platform = p.platform = Platform.instagram
        t = await s.get(VmosTask, 123)
        t.error_code = "PUBLIC_URL_UNAVAILABLE"
        t.result_json = {"phone_review_proof": {"source_id": str(p.video_id),
            "account_id": str(a.id), "android_user_id": 14, "source_sha256": "a"*64,
            **{k: True for k in ("source_selected", "source_match_verified", "caption_verified",
                "submit_intent", "publish_tap_acknowledged", "submit_completed")}}}
        url = media_url(t.finished_at - timedelta(seconds=10))
        before = (p.scheduled_time, p.actual_time, p.attempts, t.finished_at)
        await s.commit()
    return pid, aid, url, before


def test_qr_reader_accepts_only_unique_instagram_media():
    import zxingcpp
    url = "https://www.instagram.com/reel/Synthetic01/?utm_source=qr"
    barcode = zxingcpp.create_barcode(url, zxingcpp.BarcodeFormat.QRCode)
    buf = BytesIO()
    Image.fromarray(barcode.to_image(scale=5)).save(buf, format="PNG")
    assert ig.decode_media_qr(buf.getvalue()) == "https://www.instagram.com/reel/Synthetic01/"
    for wrong in ("https://evil.example/reel/Synthetic01/", "https://www.instagram.com/owner/",
                  "https://instagram.com.evil.test/reel/Synthetic01/", "http://instagram.com/reel/Synthetic01/"):
        assert ig.canonical_media_url(wrong) is None


async def test_instagram_review_confirms_exact_send_without_changing_timestamps(auth_client, monkeypatch):
    pid, aid, url, before = await instagram_pending(auth_client, monkeypatch)
    reader = AsyncMock(return_value=url)
    monkeypatch.setattr(ig, "read_media_link", reader)
    assert await review.review_post(pid, allow_phone=True)
    reader.assert_awaited_once()
    async with SessionMaker() as s:
        p = await s.get(Post, pid)
        t = await s.get(VmosTask, 123)
        assert p.status is PostStatus.published and p.post_url == url and p.error_message is None
        assert p.stats_json["publication_confirmation"]["state"] == "verified_phone"
        assert p.stats_json["publication_confirmation"]["public_page_verified"] is False
        assert t.status == "success" and t.result_json["phone_review_proof"]["source_id"] == str(p.video_id)
        assert tuple(review._utc(x) if isinstance(x, datetime) else x for x in
                     (p.scheduled_time, p.actual_time, p.attempts, t.finished_at)) == tuple(
                         review._utc(x) if isinstance(x, datetime) else x for x in before)
        assert not list(await s.scalars(select(VmosTask).where(VmosTask.status == "processing")))


@pytest.mark.parametrize("change", [{"submit_completed": False}, {"source_id": "different"},
    {"caption_verified": False}, {"source_sha256": ""}, {"android_user_id": 0}])
async def test_incomplete_or_wrong_source_never_opens_phone(auth_client, monkeypatch, change):
    pid, *_ = await instagram_pending(auth_client, monkeypatch)
    reader = AsyncMock()
    monkeypatch.setattr(ig, "read_media_link", reader)
    async with SessionMaker() as s:
        t = await s.get(VmosTask, 123)
        t.result_json = {**t.result_json, "phone_review_proof": {**t.result_json["phone_review_proof"], **change}}
        await s.commit()
    assert not await review.review_post(pid, allow_phone=True)
    reader.assert_not_awaited()
    async with SessionMaker() as s:
        p = await s.get(Post, pid)
        assert p.status is PostStatus.pending_review and p.post_url is None
        assert p.stats_json["publication_confirmation"]["state"] == "manual_review"


async def test_public_pass_defers_to_worker_phone_lane(auth_client, monkeypatch):
    pid, *_ = await instagram_pending(auth_client, monkeypatch)
    reader = AsyncMock()
    monkeypatch.setattr(ig, "read_media_link", reader)
    assert not await review.review_post(pid)
    reader.assert_not_awaited()
    async with SessionMaker() as s:
        assert (await s.get(Post, pid)).stats_json["publication_confirmation"]["state"] == "waiting_phone"


@pytest.mark.parametrize("kind", ["old_url", "duplicate", "binding_changed", "empty"])
async def test_stale_or_unrelated_result_never_becomes_published(auth_client, monkeypatch, kind):
    pid, aid, url, before = await instagram_pending(auth_client, monkeypatch)
    async def reader(account, started, finished, **options):
        if kind == "binding_changed":
            async with SessionMaker() as s:
                a = await s.get(Account, aid)
                a.vmos_android_user_id = 17
                await s.commit()
        return None if kind == "empty" else media_url(started-timedelta(days=1)) if kind == "old_url" else url
    monkeypatch.setattr(ig, "read_media_link", reader)
    if kind == "duplicate":
        async with SessionMaker() as s:
            p = await s.get(Post, pid)
            s.add(Post(account_id=aid, video_id=p.video_id, status=PostStatus.published,
                       scheduled_time=datetime.now(UTC), post_url=url))
            await s.commit()
    assert await review.review_post(pid, allow_phone=True)
    async with SessionMaker() as s:
        assert (await s.get(Post, pid)).status is PostStatus.pending_review


async def test_busy_device_does_not_consume_phone_attempt(auth_client, monkeypatch):
    pid, aid, url, before = await instagram_pending(auth_client, monkeypatch)
    async with SessionMaker() as s:
        s.add(VmosTask(id=777, account_id=aid, pad_code="REVIEW-PAD", operation="publish_direct", status="processing"))
        await s.commit()
    reader = AsyncMock()
    monkeypatch.setattr(ig, "read_media_link", reader)
    assert not await review.review_post(pid, allow_phone=True)
    reader.assert_not_awaited()
    async with SessionMaker() as s:
        p = await s.get(Post, pid)
        assert p.stats_json["publication_confirmation"].get("phone_attempts", 0) == 0


async def test_security_challenge_stops_automatic_reads(auth_client, monkeypatch):
    from app.services.vmos_phone_instagram import InstagramSecurityChallenge
    pid, *_ = await instagram_pending(auth_client, monkeypatch)
    monkeypatch.setattr(ig, "read_media_link", AsyncMock(side_effect=InstagramSecurityChallenge()))
    assert await review.review_post(pid, allow_phone=True)
    async with SessionMaker() as s:
        p = await s.get(Post, pid)
        assert p.status is PostStatus.pending_review
        assert p.stats_json["publication_confirmation"]["state"] == "manual_review"


@pytest.mark.parametrize('outcome',['published','staged','source_changed'])
async def test_uncertain_instagram_send_is_inspected_without_another_share(auth_client,monkeypatch,outcome):
    import hashlib
    from app.db.models import Video
    from app.services.storage import storage
    pid,aid,url,_=await instagram_pending(auth_client,monkeypatch)
    async with SessionMaker() as s:
        post=await s.get(Post,pid);video=await s.get(Video,post.video_id);job=await s.get(VmosTask,123)
        video.processed_path=f'review-source/{pid}.mp4'
        path=storage.path(video.processed_path);path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'expected-video')
        proof={**job.result_json['phone_review_proof'],'submit_completed':False,
               'source_sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
        job.result_json={'phone_review_proof':proof};job.error_code='SUBMISSION_INCOMPLETE'
        if outcome=='source_changed':path.write_bytes(b'other-video')
        await s.commit()
    reader=AsyncMock(side_effect=ig.SubmissionStillStaged('composer retained')) if outcome=='staged' else AsyncMock(return_value=url)
    monkeypatch.setattr(ig,'read_media_link',reader)
    await review.review_post(pid,allow_phone=True,respect_due=False)
    if outcome=='source_changed':reader.assert_not_awaited()
    else:assert reader.await_args.kwargs['after_uncertain'] is True
    async with SessionMaker() as s:
        post=await s.get(Post,pid);job=await s.get(VmosTask,123)
        assert post.status is (PostStatus.published if outcome=='published' else PostStatus.pending_review)
        if outcome=='published':assert job.result_json['phone_review_proof']['completion_confirmed_by_owner_media'] is True


@pytest.mark.parametrize('case',['composer','wrong_copy','unknown_activity'])
async def test_uncertain_instagram_preflight_preserves_unknown_or_staged_screen(monkeypatch,case):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    account=SimpleNamespace(login='owner',vmos_pad_code='PAD')
    user=15 if case=='wrong_copy' else 14
    activity='.EditorActivity' if case=='unknown_activity' else '.activity.MainTabActivity'
    client=SimpleNamespace(phone_command=AsyncMock(return_value=f'u{user} com.instagram.android/{activity}'))
    @asynccontextmanager
    async def connection():yield client
    frame=SimpleNamespace(find=lambda *_a,**_k:case=='composer')
    phone=SimpleNamespace(package_name='com.instagram.android',pad_code='PAD',android_user_id=14,
        _open_app=AsyncMock(),_screen=AsyncMock(return_value=frame),_owner_profile=lambda _:case!='composer')
    ensure=AsyncMock()
    monkeypatch.setattr(ig.vmos_tiktok,'client',connection);monkeypatch.setattr(ig,'InstagramPhone',lambda *_a,**_k:phone)
    monkeypatch.setattr(ig,'account_app_options',lambda _:{});monkeypatch.setattr(ig,'_ensure_owner_profile',ensure)
    from app.services import vmos_phone_instagram
    monkeypatch.setattr(vmos_phone_instagram,'_for_you_reels_feed',lambda _:False)
    now=datetime.now(UTC)
    with pytest.raises(ig.SubmissionStillStaged):await ig.read_media_link(account,now,now,after_uncertain=True)
    ensure.assert_not_awaited()


async def test_completed_negative_inspection_is_never_reopened(auth_client, monkeypatch):
    pid, *_ = await instagram_pending(auth_client, monkeypatch)
    async with SessionMaker() as s:
        p = await s.get(Post, pid)
        p.stats_json = {"manual_publication_reconciliation": {"result": "NOT_FOUND_IN_PROFILE"}}
        await s.commit()
    reader = AsyncMock()
    monkeypatch.setattr(ig, "read_media_link", reader)
    assert not await review.review_post(pid, allow_phone=True, respect_due=False)
    reader.assert_not_awaited()


async def test_reader_budget_and_remote_drain_fit_inside_the_phone_lease(auth_client, monkeypatch):
    pid, aid, url, _ = await instagram_pending(auth_client, monkeypatch)
    monkeypatch.setattr(review, 'PHONE_TIMEOUT', 600)
    monkeypatch.setattr(review, 'REMOTE_COMMAND_DRAIN', 180)
    requested = []
    original_timeout = ig.asyncio.timeout
    def timeout(seconds):
        requested.append(seconds)
        return original_timeout(seconds)
    monkeypatch.setattr(ig.asyncio, 'timeout', timeout)
    async def reader(*_args, **_kwargs):
        async with SessionMaker() as session:
            lease = await session.scalar(select(VmosTask).where(
                VmosTask.account_id == aid, VmosTask.phase == 'publication_link_check',
                VmosTask.status == 'processing'))
            assert lease is not None
            expiry = datetime.fromisoformat(lease.result_json['expires_at'])
            assert expiry > datetime.now(UTC) + timedelta(seconds=780)
        return url
    monkeypatch.setattr(ig, 'read_media_link', reader)
    assert await review.review_post(pid, allow_phone=True)
    assert 600 in requested
