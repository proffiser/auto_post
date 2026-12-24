from datetime import UTC, datetime, timedelta
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.db.base import SessionMaker
from app.db.models import Account, Post, PostStatus, PublishVia, VmosTask
from app.services import vmos_publication_review as review
from app.services.vmos_cloud import VMOSCloudError
from tests.test_pending_review import _ждущая


async def test_read_timeout_keeps_device_reserved_until_remote_command_drains(auth_client, monkeypatch):
    pid, aid, *_ = await pending(auth_client, monkeypatch)

    @asynccontextmanager
    async def client():
        yield object()

    phone = SimpleNamespace(_allow_publish_permissions=AsyncMock(side_effect=TimeoutError()))
    monkeypatch.setattr(review.vmos_tiktok, "client", client)
    monkeypatch.setattr(review, "TikTokPhone", lambda *args, **kwargs: phone)

    async def drain(seconds):
        assert seconds == review.REMOTE_COMMAND_DRAIN
        async with SessionMaker() as s:
            lease = await s.scalar(select(VmosTask).where(VmosTask.phase == "publication_link_check"))
            assert lease.status == "processing"
            assert review._utc(datetime.fromisoformat(lease.result_json["expires_at"])) > (
                datetime.now(UTC) + timedelta(seconds=review.PHONE_TIMEOUT + review.REMOTE_COMMAND_DRAIN + 60))

    sleep = AsyncMock(side_effect=drain)
    monkeypatch.setattr(review.asyncio, "sleep", sleep)
    assert await review.review_post(pid, allow_phone=True)
    sleep.assert_awaited_once_with(review.REMOTE_COMMAND_DRAIN)
    async with SessionMaker() as s:
        lease = await s.scalar(select(VmosTask).where(VmosTask.phase == "link_check_completed"))
        assert lease.status == "failed"
        assert (await s.get(Post, pid)).status is PostStatus.pending_review


async def pending(auth_client, monkeypatch):
    pid = await _ждущая(auth_client, monkeypatch, отправлено_часов_назад=1)
    now = datetime.now(UTC)
    async with SessionMaker() as s:
        p = await s.get(Post, pid)
        a = await s.get(Account, p.account_id)
        a.publish_via = PublishVia.vmos
        a.vmos_pad_code = "REVIEW-PAD"
        a.vmos_android_user_id = 14
        a.vmos_manual_login_verified_at = now
        p.external_ref = "vmos:123"
        p.actual_time = now - timedelta(minutes=2)
        s.add(VmosTask(id=123, account_id=a.id, post_id=p.id, pad_code=a.vmos_pad_code,
                       operation="publish_direct", status="uncertain",
                       created_at=now - timedelta(minutes=5), finished_at=now - timedelta(minutes=2)))
        await s.commit()
        return pid, a.id, a.login, p.caption, p.video_id


async def test_524_retries_only_reading_and_keeps_schedule_and_send_attempts(auth_client, monkeypatch):
    pid, aid, login, caption, vid = await pending(auth_client, monkeypatch)
    reader = AsyncMock(side_effect=VMOSCloudError("VMOS HTTP 524 https://signed.example/private-token"))
    monkeypatch.setattr(review, "_read_link", reader)
    async with SessionMaker() as s:
        p = await s.get(Post, pid)
        old_time, attempts = p.scheduled_time, p.attempts
        later = Post(account_id=aid, video_id=vid, status=PostStatus.scheduled,
                     scheduled_time=datetime.now(UTC) + timedelta(hours=2))
        s.add(later)
        await s.commit()
        later_id, later_time = later.id, later.scheduled_time
    assert await review.review_post(pid, allow_phone=True)
    assert not await review.review_post(pid, allow_phone=True)
    reader.assert_awaited_once()
    async with SessionMaker() as s:
        p = await s.get(Post, pid)
        assert p.status is PostStatus.pending_review and p.post_url is None
        assert p.scheduled_time == old_time and p.attempts == attempts
        assert review._utc((await s.get(Post, later_id)).scheduled_time) == review._utc(later_time)
        state = p.stats_json["publication_confirmation"]
        assert state["state"] == "waiting_phone" and state["phone_attempts"] == 1
        assert "HTTP 524" in p.error_message and "private-token" not in p.error_message
        leases = list(await s.scalars(select(VmosTask).where(VmosTask.operation == "live_control")))
        assert len(leases) == 1 and leases[0].status == "failed"
        assert (await s.get(VmosTask, 123)).status == "uncertain"


async def test_older_send_is_not_mapped_to_latest_post(auth_client, monkeypatch):
    pid, aid, login, caption, vid = await pending(auth_client, monkeypatch)
    reader = AsyncMock()
    monkeypatch.setattr(review, "_read_link", reader)
    async with SessionMaker() as s:
        s.add(Post(account_id=aid, video_id=vid, status=PostStatus.pending_review,
                   scheduled_time=datetime.now(UTC), actual_time=datetime.now(UTC)))
        await s.commit()
    await review.review_post(pid, allow_phone=True)
    reader.assert_not_awaited()
    async with SessionMaker() as s:
        p = await s.get(Post, pid)
        assert p.status is PostStatus.pending_review
        assert p.stats_json["publication_confirmation"]["state"] == "manual_review"


async def test_busy_phone_does_not_spend_a_read_attempt(auth_client, monkeypatch):
    pid, aid, login, caption, vid = await pending(auth_client, monkeypatch)
    reader = AsyncMock()
    monkeypatch.setattr(review, "_read_link", reader)
    async with SessionMaker() as s:
        s.add(VmosTask(id=-456, account_id=aid, pad_code="REVIEW-PAD", operation="warmup_direct", status="processing"))
        await s.commit()
    await review.review_post(pid, allow_phone=True)
    reader.assert_not_awaited()
    async with SessionMaker() as s:
        state = (await s.get(Post, pid)).stats_json["publication_confirmation"]
        assert state["state"] == "waiting_phone" and state.get("phone_attempts", 0) == 0


@pytest.mark.parametrize("state,blocked,expected", [
    (PostStatus.scheduled, True, False),
    (PostStatus.scheduled, False, True),
    (PostStatus.publishing, True, True),
])
async def test_imminent_send_excludes_only_tail_blocked_by_unfinished_submission(
        auth_client, monkeypatch, state, blocked, expected):
    pid, aid, login, caption, vid = await pending(auth_client, monkeypatch)
    async with SessionMaker() as s:
        task = await s.get(VmosTask, 123)
        task.error_code = "SUBMISSION_INCOMPLETE" if blocked else None
        now = datetime.now(UTC)
        s.add(Post(account_id=aid, video_id=vid, status=state, scheduled_time=now))
        await s.commit()
        assert await review._imminent_publication(s, "REVIEW-PAD", now) is expected
        # A blocked account does not disable priority for another account.
        assert not await review._imminent_publication(s, "OTHER-PAD", now)


async def test_incomplete_submission_never_navigates_to_profile_or_polls_forever(auth_client, monkeypatch):
    pid, aid, login, caption, vid = await pending(auth_client, monkeypatch)
    reader = AsyncMock()
    monkeypatch.setattr(review, '_read_link', reader)
    async with SessionMaker() as s:
        task = await s.get(VmosTask,123)
        task.error_code = 'SUBMISSION_INCOMPLETE'
        task.result_json = {'phone_review_proof':{'submit_intent':True,'source_selected':True}}
        await s.commit()
    assert not await review.review_post(pid, allow_phone=True)
    assert not await review.review_post(pid, allow_phone=True)
    reader.assert_not_awaited()
    async with SessionMaker() as s:
        post = await s.get(Post,pid)
        assert post.status is PostStatus.pending_review and post.post_url is None
        state = post.stats_json['publication_confirmation']
        assert state['state'] == 'submission_incomplete' and state['next_check_at'] is None


async def test_phone_reads_stop_after_three_failures_without_failing_the_post(auth_client, monkeypatch):
    pid, aid, login, caption, vid = await pending(auth_client, monkeypatch)
    reader = AsyncMock(return_value=None)
    monkeypatch.setattr(review, "_read_link", reader)
    for i in range(3):
        await review.review_post(pid, allow_phone=True, respect_due=False)
    await review.review_post(pid, allow_phone=True)
    assert reader.await_count == 3
    async with SessionMaker() as s:
        p = await s.get(Post, pid)
        assert p.status is PostStatus.pending_review
        assert p.stats_json["publication_confirmation"]["state"] == "manual_review"


async def test_read_link_can_confirm_matching_public_video(auth_client, monkeypatch):
    pid, aid, login, caption, vid = await pending(auth_client, monkeypatch)
    url = f"https://www.tiktok.com/@{login}/video/{int((datetime.now(UTC)-timedelta(minutes=3)).timestamp()) << 32}"
    monkeypatch.setattr(review, "_read_link", AsyncMock(return_value=url))
    monkeypatch.setattr(review, "public_video_detail", lambda *_: (url, caption, datetime.now(UTC) - timedelta(minutes=3)))
    await review.review_post(pid, allow_phone=True)
    async with SessionMaker() as s:
        p = await s.get(Post, pid)
        assert p.status is PostStatus.published and p.post_url == url
        assert (await s.get(VmosTask, 123)).status == "success"


async def test_public_video_outside_send_window_cannot_confirm_post(auth_client, monkeypatch):
    pid, aid, login, caption, vid = await pending(auth_client, monkeypatch)
    url = f"https://www.tiktok.com/@{login}/video/{int((datetime.now(UTC)-timedelta(minutes=3)).timestamp()) << 32}"
    monkeypatch.setattr(review, "_read_link", AsyncMock(return_value=url))
    monkeypatch.setattr(review, "public_video_detail", lambda *_: (url, caption, datetime.now(UTC) + timedelta(hours=2)))
    await review.review_post(pid, allow_phone=True)
    async with SessionMaker() as s:
        p = await s.get(Post, pid)
        assert p.status is PostStatus.pending_review and p.post_url is None
        assert p.stats_json["publication_confirmation"]["state"] == "manual_review"


async def test_unapproved_music_is_not_automatically_continued(auth_client, monkeypatch):
    pid, aid, login, caption, vid = await pending(auth_client, monkeypatch)
    reader = AsyncMock()
    monkeypatch.setattr(review, "_read_link", reader)
    async with SessionMaker() as s:
        t = await s.get(VmosTask, 123)
        t.error_code = "MUSIC_RIGHTS_CONFIRMATION_REQUIRED"
        await s.commit()
    await review.review_post(pid, allow_phone=True)
    reader.assert_not_awaited()
    async with SessionMaker() as s:
        assert (await s.get(Post, pid)).stats_json["publication_confirmation"]["state"] == "manual_review"


async def test_link_reader_does_not_publish_or_switch_accounts(monkeypatch):
    from types import SimpleNamespace
    from contextlib import asynccontextmanager
    from uuid import uuid4
    @asynccontextmanager
    async def client():
        yield object()
    phone = SimpleNamespace(_allow_publish_permissions=AsyncMock(),
                            verify_account=AsyncMock(return_value=False),
                            _share_url=AsyncMock(return_value=None),
                            candidate_video_url=None,
                            publish=AsyncMock(), profile=SimpleNamespace(back=AsyncMock()))
    monkeypatch.setattr(review.vmos_tiktok, "client", client)
    monkeypatch.setattr(review, "TikTokPhone", lambda *a, **k: phone)
    account = SimpleNamespace(vmos_pad_code="PAD", login="account", vmos_android_user_id=14, vmos_app_package=None)
    await review._read_link(account, "caption", datetime.now(UTC))
    phone.verify_account.assert_awaited_once_with(allow_switch=False)
    assert phone._share_url.await_args.kwargs['verify_public'] is False
    phone.publish.assert_not_awaited()


@pytest.mark.parametrize("candidate", ["matching", "wrong_owner", "old", "missing"])
async def test_link_reader_keeps_validated_url_when_profile_cleanup_times_out(monkeypatch, candidate):
    now = datetime.now(UTC)
    started = now - timedelta(minutes=5)
    created = now - timedelta(days=1) if candidate == "old" else now - timedelta(minutes=1)
    owner = "another" if candidate == "wrong_owner" else "account"
    url = f"https://www.tiktok.com/@{owner}/video/{int(created.timestamp()) << 32}"

    @asynccontextmanager
    async def client():
        yield object()

    phone = SimpleNamespace(_allow_publish_permissions=AsyncMock(),
                            verify_account=AsyncMock(return_value=False),
                            candidate_video_url=None, publish=AsyncMock())

    async def read_then_cleanup(*args, **kwargs):
        phone.candidate_video_url = None if candidate == "missing" else url
        raise TimeoutError()

    phone._share_url = AsyncMock(side_effect=read_then_cleanup)
    monkeypatch.setattr(review.vmos_tiktok, "client", client)
    monkeypatch.setattr(review, "TikTokPhone", lambda *a, **k: phone)
    sleep = AsyncMock()
    monkeypatch.setattr(review.asyncio, "sleep", sleep)
    account = SimpleNamespace(vmos_pad_code="PAD", login="account", vmos_android_user_id=14, vmos_app_package=None)
    if candidate == "matching":
        assert await review._read_link(account, "caption", started) == url
    else:
        with pytest.raises(TimeoutError):
            await review._read_link(account, "caption", started)
    sleep.assert_awaited_once_with(review.REMOTE_COMMAND_DRAIN)
    phone.publish.assert_not_awaited()


async def test_completed_manual_inspection_survives_legacy_scan(auth_client, monkeypatch):
    pid, aid, login, caption, vid = await pending(auth_client, monkeypatch)
    reader = AsyncMock()
    monkeypatch.setattr(review, "_read_link", reader)
    async with SessionMaker() as s:
        p = await s.get(Post, pid)
        p.stats_json = {"manual_publication_reconciliation": {"result": "NOT_FOUND_IN_PROFILE"}}
        review._state(p, "manual_review", "Ролик не найден при ручной сверке", datetime.now(UTC))
        await s.commit()
    await review.review_post(pid, allow_phone=True, respect_due=False)
    reader.assert_not_awaited()
    async with SessionMaker() as s:
        assert (await s.get(Post, pid)).error_message == "Ролик не найден при ручной сверке"


async def test_public_check_preserves_owner_inspection_result(auth_client, monkeypatch):
    pid, aid, login, caption, vid = await pending(auth_client, monkeypatch)
    url = f"https://www.tiktok.com/@{login}/video/{int((datetime.now(UTC)-timedelta(minutes=3)).timestamp()) << 32}"
    async with SessionMaker() as s:
        p = await s.get(Post, pid)
        p.stats_json = {"manual_publication_reconciliation": {"result": "OWNER_PROFILE_MATCH"}}
        task = await s.get(VmosTask, 123)
        task.result_json = {"candidate_url": url}
        await s.commit()
    await review.review_post(pid, public_probe=lambda *_: None, respect_due=False)
    async with SessionMaker() as s:
        p = await s.get(Post, pid)
        assert p.status is PostStatus.pending_review and p.post_url is None
        assert "при ручной сверке" in p.error_message.casefold()
        assert p.stats_json["manual_publication_reconciliation"]["result"] == "OWNER_PROFILE_MATCH"


async def complete_phone_proof(auth_client, monkeypatch):
    pid, aid, login, caption, vid = await pending(auth_client, monkeypatch)
    number = str(int((datetime.now(UTC)-timedelta(minutes=3)).timestamp()) << 32)
    url = f"https://www.tiktok.com/@{login}/video/{number}"
    async with SessionMaker() as s:
        p = await s.get(Post, pid)
        p.stats_json = {"manual_publication_reconciliation": {
            "checked_at": datetime.now(UTC).isoformat(), "result": "OWNER_PROFILE_MATCH",
            "candidate_url": url, "matched_account": login, "android_user_id": 14,
            "source_id": str(vid), "owner_handle_verified": True, "public_grid_verified": True,
            "source_match_verified": True, "caption_verified": True, "audience_everyone_verified": True,
        }}
        await s.commit()
    return pid, aid, url


async def test_explicit_phone_confirmation_requires_recorded_inspection(auth_client, monkeypatch):
    pid, aid, login, caption, vid = await pending(auth_client, monkeypatch)
    response = await auth_client.post(f"/posts/{pid}/confirm-mobile", json={
        "post_url": f"https://www.tiktok.com/@{login}/video/{int((datetime.now(UTC)-timedelta(minutes=3)).timestamp()) << 32}",
        "confirmation_method": "RECORDED_PHONE_REVIEW",
    })
    assert response.status_code == 422
    async with SessionMaker() as s:
        assert (await s.get(Post, pid)).status is PostStatus.pending_review


async def test_explicit_recorded_confirmation_is_success_without_claiming_web_proof(auth_client, monkeypatch):
    pid, aid, url = await complete_phone_proof(auth_client, monkeypatch)
    async with SessionMaker() as s:
        before = await s.get(Post, pid)
        schedule, actual = before.scheduled_time, before.actual_time
        finished = (await s.get(VmosTask, 123)).finished_at
    response = await auth_client.post(f"/posts/{pid}/confirm-mobile", json={
        "post_url": url, "confirmation_method": "RECORDED_PHONE_REVIEW",
    })
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "published" and response.json()["confirmationState"] == "verified_phone"
    async with SessionMaker() as s:
        p = await s.get(Post, pid);t = await s.get(VmosTask, 123)
        assert p.post_url == url and p.error_message is None
        assert p.scheduled_time == schedule and p.actual_time == actual and review._utc(t.finished_at) == review._utc(finished)
        assert p.stats_json["publication_confirmation"]["public_page_verified"] is False
        assert t.status == "success" and t.phase == "phone_review_confirmed"


@pytest.mark.parametrize('case', ['verified', 'not_explicit', 'no_readback', 'wrong_caption',
                                  'wrong_visual_source', 'too_late', 'intervening_submit',
                                  'later_submit_after_media', 'later_submit_near_media'])
async def test_delayed_platform_id_requires_stronger_explicit_inspection(auth_client, monkeypatch, case):
    pid, aid, _ = await complete_phone_proof(auth_client, monkeypatch)
    now = datetime.now(UTC)
    submitted = now-timedelta(minutes=38)
    media_time = submitted+timedelta(minutes=31 if case == 'too_late' else 16)
    async with SessionMaker() as s:
        p = await s.get(Post, pid);a = await s.get(Account, aid);t = await s.get(VmosTask, 123)
        t.created_at = submitted-timedelta(minutes=2)
        t.finished_at = submitted+timedelta(minutes=2)
        t.error_code = 'SUBMISSION_INCOMPLETE'
        t.result_json = {'phone_review_proof': {'posted_after': submitted.isoformat(),
                         'submit_intent': True, 'publish_tap_acknowledged': True, 'source_sha256': 'c'*64}}
        url = f'https://www.tiktok.com/@{a.login}/video/{int(media_time.timestamp()) << 32}'
        proof = {**p.stats_json['manual_publication_reconciliation'], 'candidate_url': url,
                 'delayed_processing_review': case != 'not_explicit',
                 'caption_readback_verified': case != 'no_readback',
                 'caption_readback': 'different caption' if case == 'wrong_caption' else p.caption,
                 'source_visual_verified': True,
                 'source_visual_evidence': {'source_id': 'wrong' if case == 'wrong_visual_source' else str(p.video_id),
                                          'source_sha256': 'c'*64}}
        p.stats_json = {**p.stats_json, 'manual_publication_reconciliation': proof}
        if case in ('intervening_submit', 'later_submit_after_media', 'later_submit_near_media'):
            later_created = (submitted+timedelta(minutes=10) if case == 'intervening_submit'
                             else media_time+timedelta(minutes=5 if case == 'later_submit_after_media' else 1))
            s.add(VmosTask(id=124, account_id=aid, pad_code=t.pad_code, operation='publish_direct',
                           status='uncertain', created_at=later_created,
                           result_json={'phone_review_proof': {'submit_intent': True}}))
        await s.commit()
        schedule, actual, finished = p.scheduled_time, p.actual_time, t.finished_at
    response = await auth_client.post(f'/posts/{pid}/confirm-mobile', json={
        'post_url': url, 'confirmation_method': 'RECORDED_PHONE_REVIEW'})
    verified = case in ('verified', 'later_submit_after_media')
    assert response.status_code == (200 if verified else 422), response.text
    async with SessionMaker() as s:
        p=await s.get(Post,pid);t=await s.get(VmosTask,123)
        assert p.scheduled_time == schedule and p.actual_time == actual and review._utc(t.finished_at) == review._utc(finished)
        assert p.status is (PostStatus.published if verified else PostStatus.pending_review)


async def test_phone_confirmation_rejects_a_changed_source(auth_client, monkeypatch):
    pid, aid, url = await complete_phone_proof(auth_client, monkeypatch)
    async with SessionMaker() as s:
        p = await s.get(Post, pid)
        proof = {**p.stats_json["manual_publication_reconciliation"], "source_id": "another-source"}
        p.stats_json = {**p.stats_json, "manual_publication_reconciliation": proof}
        await s.commit()
    response = await auth_client.post(f"/posts/{pid}/confirm-mobile", json={
        "post_url": url, "confirmation_method": "RECORDED_PHONE_REVIEW",
    })
    assert response.status_code == 422


@pytest.mark.parametrize("complete", [True, False])
async def test_authorized_retry_needs_all_phone_checks(auth_client, monkeypatch, complete):
    pid, aid, url = await complete_phone_proof(auth_client, monkeypatch)
    async with SessionMaker() as s:
        p = await s.get(Post, pid)
        proof = p.stats_json["manual_publication_reconciliation"]
        p.stats_json = {"authorized_phone_review_retry": {
            "operator_requested": True, "account_id": str(aid), "source_id": str(p.video_id)}}
        t = await s.get(VmosTask, 123)
        t.result_json = {"candidate_url": url, "phone_review_proof": {
            **proof, "account_id": str(aid), "submit_completed": complete,
            "source_sha256": "a"*64}}
        await s.commit()
    await review.review_post(pid, public_probe=lambda *_: None)
    async with SessionMaker() as s:
        p = await s.get(Post, pid)
        assert p.status is (PostStatus.published if complete else PostStatus.pending_review)
        if complete:
            assert p.stats_json["publication_confirmation"]["state"] == "verified_phone"
            assert p.stats_json["manual_publication_reconciliation"]["review_mode"] == "authorized_retry_phone_checks"


async def test_stale_candidate_does_not_throw_or_reuse_previous_publication(auth_client, monkeypatch):
    pid,aid,url = await complete_phone_proof(auth_client,monkeypatch)
    old_number = int((datetime.now(UTC)-timedelta(days=1)).timestamp()) << 32
    async with SessionMaker() as s:
        p = await s.get(Post,pid)
        proof = p.stats_json['manual_publication_reconciliation']
        old_url = url.rsplit('/',1)[0]+'/'+str(old_number)
        p.stats_json = {'authorized_phone_review_retry':{
            'operator_requested':True,'source_id':str(p.video_id),'account_id':str(aid)}}
        task = await s.get(VmosTask,123)
        task.result_json = {'candidate_url':old_url,'phone_review_proof':{
            **proof,'candidate_url':old_url,'account_id':str(aid),'submit_completed':True,'source_sha256':'a'*64}}
        await s.commit()
    assert not await review.review_post(pid,allow_phone=False,respect_due=False)
    async with SessionMaker() as s:
        p=await s.get(Post,pid);task=await s.get(VmosTask,123)
        assert p.status==PostStatus.pending_review and p.post_url is None
        assert p.stats_json['publication_confirmation']['state']=='waiting_phone'
        assert 'candidate_url' not in task.result_json
        assert task.result_json['rejected_candidates'][0]['url']==old_url


@pytest.mark.parametrize('failure', [None, 'source_changed', 'incomplete', 'old_url', 'wrong_owner', 'duplicate'])
async def test_recovered_phone_link_completes_authorized_inspection(auth_client, monkeypatch, failure):
    pid, aid, url = await complete_phone_proof(auth_client, monkeypatch)
    async with SessionMaker() as s:
        p = await s.get(Post, pid)
        proof = dict(p.stats_json['manual_publication_reconciliation'])
        proof.pop('candidate_url', None)
        proof.update(account_id=str(aid), submit_completed=True, source_sha256='a'*64)
        if failure == 'source_changed': proof['source_id'] = 'different-source'
        if failure == 'incomplete': proof['submit_completed'] = False
        p.stats_json = {'authorized_phone_review_retry': {
            'operator_requested': True, 'account_id': str(aid), 'source_id': str(p.video_id)}}
        task = await s.get(VmosTask, 123)
        task.result_json = {'phone_review_proof': proof}
        if failure == 'duplicate':
            s.add(Post(account_id=aid, video_id=p.video_id, status=PostStatus.published,
                       scheduled_time=datetime.now(UTC), post_url=url))
        before = p.scheduled_time, p.actual_time, p.attempts, task.finished_at
        await s.commit()
    returned = url
    if failure == 'old_url':
        returned = url.rsplit('/', 1)[0] + '/' + str(int((datetime.now(UTC)-timedelta(days=1)).timestamp()) << 32)
    if failure == 'wrong_owner': returned = url.replace('/@acct/', '/@other/')
    if failure == 'wrong_owner' and returned == url:
        from urllib.parse import urlsplit
        returned = 'https://www.tiktok.com/@other/video/' + urlsplit(url).path.rsplit('/', 1)[1]
    reader = AsyncMock(return_value=returned)
    monkeypatch.setattr(review, '_read_link', reader)
    assert await review.review_post(pid, allow_phone=True, public_probe=lambda *_: None)
    reader.assert_awaited_once()
    async with SessionMaker() as s:
        p = await s.get(Post, pid); task = await s.get(VmosTask, 123)
        assert p.status is (PostStatus.published if failure is None else PostStatus.pending_review)
        if failure is None:
            assert p.post_url == url
            assert p.stats_json['publication_confirmation']['state'] == 'verified_phone'
            assert p.stats_json['publication_confirmation']['public_page_verified'] is False
        assert (p.scheduled_time, p.actual_time, p.attempts, task.finished_at) == before
        assert not list(await s.scalars(select(VmosTask).where(VmosTask.status == 'processing')))
