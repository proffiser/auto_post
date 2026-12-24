from datetime import datetime, UTC, timedelta
import hashlib
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.db.base import SessionMaker
from app.db.models import Post, Account, Video, VmosTask, PostStatus
from app.services import vmos_publication_review as review
from app.services.vmos_submission_evidence import caption_digest, PhoneLink, PhoneSubmissionStillStaged
from app.services.storage import storage
from tests.test_vmos_publication_review import pending


async def verified_send(client, monkeypatch):
    pid, aid, login, caption, vid = await pending(client, monkeypatch)
    number = str(int((datetime.now(UTC)-timedelta(minutes=3)).timestamp()) << 32)
    url = f'https://www.tiktok.com/@{login}/video/{number}'
    async with SessionMaker() as s:
        post = await s.get(Post, pid); video = await s.get(Video, vid); job = await s.get(VmosTask, 123)
        video.processed_path = f'evidence/{pid}.mp4'
        path = storage.path(video.processed_path);path.parent.mkdir(parents=True, exist_ok=True);path.write_bytes(b'validated-source')
        job.error_code = 'PUBLIC_URL_UNAVAILABLE'
        job.result_json = {'candidate_url':url, 'phone_review_proof':{
            'source_id':str(vid), 'account_id':str(aid), 'android_user_id':14,
            'source_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
            'caption_sha256':caption_digest(caption), 'candidate_url':url,
            'checked_at':datetime.now(UTC).isoformat(),
            **{key:True for key in ('source_selected','source_match_verified','caption_verified','submit_intent',
                'publish_tap_acknowledged','submit_completed','owner_handle_verified','public_grid_verified','audience_everyone_verified')},
        }}
        before = (post.scheduled_time, post.actual_time, post.attempts, job.finished_at)
        await s.commit()
    return pid, aid, vid, url, before


@pytest.mark.parametrize('case', ['valid','missing_digest','wrong_digest','wrong_source','changed_file',
    'wrong_copy','missing_ack','missing_grid','wrong_owner','duplicate','overlap','stale_url'])
async def test_auto_confirmation_requires_complete_unchanged_unique_phone_evidence(auth_client, monkeypatch, case):
    pid, aid, vid, url, before = await verified_send(auth_client, monkeypatch)
    public = AsyncMock()
    monkeypatch.setattr(review, '_read_link', public)
    probe = lambda *_: None
    async with SessionMaker() as s:
        post = await s.get(Post,pid);job = await s.get(VmosTask,123);data=dict(job.result_json);proof=dict(data['phone_review_proof'])
        if case=='missing_digest':proof.pop('caption_sha256')
        if case=='wrong_digest':post.caption='edited after submission'
        if case=='wrong_source':proof['source_id']='other'
        if case=='changed_file':storage.path((await s.get(Video,vid)).processed_path).write_bytes(b'new-source')
        if case=='wrong_copy':proof['android_user_id']=0
        if case=='missing_ack':proof['publish_tap_acknowledged']=False
        if case=='missing_grid':proof['public_grid_verified']=False
        if case=='wrong_owner':data['candidate_url']=proof['candidate_url']=url.replace('/@','/@wrong_')
        if case=='duplicate':s.add(Post(account_id=aid,video_id=vid,status=PostStatus.published,scheduled_time=datetime.now(UTC),post_url=url))
        if case=='overlap':s.add(VmosTask(id=124,account_id=aid,pad_code=job.pad_code,operation='publish_direct',status='uncertain',
            created_at=job.created_at+timedelta(seconds=10),result_json={'phone_review_proof':{'submit_intent':True}}))
        if case=='stale_url':
            owner=(await s.get(Account,aid)).login
            data['candidate_url']=proof['candidate_url']=f'https://www.tiktok.com/@{owner}/video/{int((datetime.now(UTC)-timedelta(days=1)).timestamp())<<32}'
        job.result_json={**data,'phone_review_proof':proof};await s.commit()
    await review.review_post(pid,allow_phone=False,respect_due=False,public_probe=probe)
    public.assert_not_awaited()
    async with SessionMaker() as s:
        post=await s.get(Post,pid);job=await s.get(VmosTask,123)
        assert post.status is (PostStatus.published if case=='valid' else PostStatus.pending_review)
        assert (post.scheduled_time,post.actual_time,post.attempts,job.finished_at)==before
        if case=='valid':
            assert post.post_url==url and post.stats_json['publication_confirmation']['public_page_verified'] is False
            assert job.result_json['confirmation_source']=='persisted_phone_evidence'


async def test_missing_public_description_is_pending_metadata_not_wrong_caption(auth_client, monkeypatch):
    pid, aid, vid, url, before=await verified_send(auth_client,monkeypatch)
    async with SessionMaker() as s:
        job=await s.get(VmosTask,123);data=dict(job.result_json);proof=dict(data['phone_review_proof']);proof.pop('caption_sha256')
        job.result_json={**data,'phone_review_proof':proof};await s.commit()
    await review.review_post(pid,public_probe=lambda *_:(url,'',datetime.now(UTC)-timedelta(minutes=3)),respect_due=False)
    async with SessionMaker() as s:
        post=await s.get(Post,pid)
        assert post.status is PostStatus.pending_review
        assert post.stats_json['publication_confirmation']['state']=='waiting_public'
        assert post.stats_json['publication_confirmation']['next_check_at']


@pytest.mark.parametrize('staged',[False,True])
async def test_uncertain_submission_is_only_read_and_never_resubmitted(auth_client,monkeypatch,staged):
    pid, aid, vid, url, before=await verified_send(auth_client,monkeypatch)
    async with SessionMaker() as s:
        job=await s.get(VmosTask,123);data=dict(job.result_json);proof=dict(data['phone_review_proof'])
        proof.pop('submit_completed');proof.pop('candidate_url');proof.pop('owner_handle_verified');proof.pop('public_grid_verified')
        job.error_code='SUBMISSION_INCOMPLETE';job.result_json={'phone_review_proof':proof};await s.commit()
    reader=AsyncMock(side_effect=PhoneSubmissionStillStaged('composer retained')) if staged else AsyncMock(
        return_value=PhoneLink(url,{'candidate_url':url,'owner_handle_verified':True,'public_grid_verified':True}))
    monkeypatch.setattr(review,'_read_link',reader)
    await review.review_post(pid,allow_phone=True,respect_due=False,public_probe=lambda *_:None)
    assert reader.await_args.kwargs['uncertain_submission'] is True
    async with SessionMaker() as s:
        post=await s.get(Post,pid)
        assert post.status is (PostStatus.pending_review if staged else PostStatus.published)
        if staged:assert post.stats_json['publication_confirmation']['state']=='submission_incomplete'


@pytest.mark.parametrize('state,minutes,expected', [('waiting_phone',0,True),('waiting_phone',4,True),
    ('waiting_phone',20,False),('manual_review',0,False),('submission_incomplete',0,False),('waiting_public',0,False)])
async def test_due_read_only_review_has_priority_over_optional_warmup(auth_client,monkeypatch,state,minutes,expected):
    from app.services.vmos_submission_evidence import review_has_phone_priority
    pid,*_=await pending(auth_client,monkeypatch)
    now=datetime.now(UTC)
    async with SessionMaker() as s:
        post=await s.get(Post,pid);post.stats_json={'publication_confirmation':{'state':state,'next_check_at':(now+timedelta(minutes=minutes)).isoformat()}}
        await s.commit()
        assert await review_has_phone_priority(s,'REVIEW-PAD',now) is expected
        assert not await review_has_phone_priority(s,'OTHER-PAD',now)


@pytest.mark.parametrize('case',['normal_feed','composer','wrong_copy'])
async def test_uncertain_reader_never_navigates_out_of_a_composer(monkeypatch,case):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from app.services import vmos_android_profiles,vmos_phone_tiktok
    from app.services.vmos_screen import PhoneScreen,ScreenLine
    now=datetime.now(UTC);url=f'https://www.tiktok.com/@fixture/video/{int(now.timestamp())<<32}'
    focus='u'+('15' if case=='wrong_copy' else '14')+' com.zhiliaoapp.musically/.SplashActivity'
    client=SimpleNamespace(phone_command=AsyncMock(return_value=focus))
    @asynccontextmanager
    async def connection():yield client
    phone=SimpleNamespace(package_name='com.zhiliaoapp.musically',phone_review_proof={},candidate_video_url=None,
        _allow_publish_permissions=AsyncMock(),verify_account=AsyncMock(return_value=False),_share_url=AsyncMock(return_value=url),
        profile=SimpleNamespace(back=AsyncMock()))
    screen=PhoneScreen((ScreenLine('Опубликовать',600,2200,1000,2350),)) if case=='composer' else PhoneScreen((
        ScreenLine('Главная',20,2200,200,2350),ScreenLine('Профиль',820,2200,1040,2350)))
    monkeypatch.setattr(review.vmos_tiktok,'client',connection)
    monkeypatch.setattr(review,'TikTokPhone',lambda *_a,**_k:phone)
    monkeypatch.setattr(vmos_android_profiles,'open_profile',AsyncMock())
    monkeypatch.setattr(vmos_phone_tiktok,'read_screen',AsyncMock(return_value=screen))
    account=SimpleNamespace(vmos_pad_code='PAD',login='fixture',vmos_android_user_id=14,vmos_app_package=None)
    if case=='normal_feed':assert await review._read_link(account,'caption',now,uncertain_submission=True)==url
    else:
        with pytest.raises(PhoneSubmissionStillStaged):await review._read_link(account,'caption',now,uncertain_submission=True)
        phone.verify_account.assert_not_awaited();phone._share_url.assert_not_awaited();phone.profile.back.assert_not_awaited()


async def test_binding_changed_during_phone_read_cannot_confirm_post(auth_client,monkeypatch):
    pid,aid,vid,url,_=await verified_send(auth_client,monkeypatch)
    async with SessionMaker() as s:
        job=await s.get(VmosTask,123);proof=dict(job.result_json['phone_review_proof'])
        proof.pop('submit_completed');proof.pop('candidate_url');job.result_json={'phone_review_proof':proof}
        job.error_code='SUBMISSION_INCOMPLETE';await s.commit()
    async def read(*_a,**_k):
        async with SessionMaker() as s:
            account=await s.get(Account,aid);account.vmos_android_user_id=15;await s.commit()
        return PhoneLink(url,{'candidate_url':url,'owner_handle_verified':True,'public_grid_verified':True})
    monkeypatch.setattr(review,'_read_link',read)
    await review.review_post(pid,allow_phone=True,respect_due=False,public_probe=lambda *_:None)
    async with SessionMaker() as s:
        post=await s.get(Post,pid)
        assert post.status is PostStatus.pending_review and post.post_url is None
        assert post.stats_json['publication_confirmation']['state']=='manual_review'
