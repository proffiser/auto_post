from datetime import datetime,UTC,timedelta
from unittest.mock import AsyncMock

import pytest

from app.db.base import SessionMaker
from app.db.models import Post,Account,AccountStatus,PostStatus,PublishVia,VmosTask
from app.services import posting,vmos_tasks
from app.services.vmos_submission_evidence import review_has_phone_priority
from tests.test_vmos_submission_evidence import verified_send


async def waiting_and_next(client,monkeypatch):
    pid,aid,vid,url,_=await verified_send(client,monkeypatch)
    now=datetime.now(UTC)
    async with SessionMaker() as s:
        prior=await s.get(Post,pid);owner=await s.get(Account,aid);job=await s.get(VmosTask,123)
        data=dict(job.result_json);proof=dict(data['phone_review_proof']);data.pop('candidate_url');proof.pop('candidate_url')
        job.result_json={**data,'phone_review_proof':proof};prior.stats_json={}
        other=Account(user_id=owner.user_id,login='next_fixture',platform=owner.platform,password_encrypted=owner.password_encrypted,
            publish_via=PublishVia.vmos,vmos_pad_code=owner.vmos_pad_code,vmos_android_user_id=16,
            status=AccountStatus.active,vmos_manual_login_verified_at=now)
        s.add(other);await s.flush()
        next_post=Post(account_id=other.id,video_id=vid,platform=owner.platform,status=PostStatus.scheduled,
            scheduled_time=now-timedelta(seconds=1),caption='next')
        s.add(next_post);await s.commit()
        return pid,next_post.id,owner.vmos_pad_code


@pytest.mark.parametrize('case',['new_result','waiting_read','active_publish','manual_exception','missing_session','has_link'])
async def test_confirmation_gets_free_phone_before_another_account_publish(auth_client,monkeypatch,case):
    pid,next_pid,pad=await waiting_and_next(auth_client,monkeypatch)
    async with SessionMaker() as s:
        prior=await s.get(Post,pid);job=await s.get(VmosTask,123);next_post=await s.get(Post,next_pid)
        if case=='waiting_read':prior.stats_json={'publication_confirmation':{'state':'waiting_phone','next_check_at':datetime.now(UTC).isoformat()}}
        if case=='active_publish':next_post.status=PostStatus.publishing
        if case=='manual_exception':prior.stats_json={'publication_confirmation':{'state':'manual_review'}}
        if case=='missing_session':(await s.get(Account,prior.account_id)).vmos_manual_login_verified_at=None
        if case=='has_link':job.result_json={**job.result_json,'candidate_url':job.result_json['phone_review_proof'].get('candidate_url','https://www.tiktok.com/@fixture/video/123')}
        await s.commit()
        eligible=case in ('new_result','waiting_read','active_publish')
        assert await review_has_phone_priority(s,pad,datetime.now(UTC)) is eligible
        assert await vmos_tasks.publication_has_phone_priority(s,pad,datetime.now(UTC)+timedelta(minutes=5)) is (
            case not in ('new_result','waiting_read'))


async def test_new_post_defers_without_upload_or_attempt_when_result_needs_read(auth_client,monkeypatch):
    pid,next_pid,pad=await waiting_and_next(auth_client,monkeypatch)
    publisher=AsyncMock();monkeypatch.setitem(posting.ПУБЛИКАТОРЫ,(PublishVia.vmos,'tiktok'),publisher)
    # Enum string values compare equal; use the actual account platform key.
    async with SessionMaker() as s:
        prior=await s.get(Post,pid);account=await s.get(Account,prior.account_id)
        monkeypatch.setitem(posting.ПУБЛИКАТОРЫ,(PublishVia.vmos,account.platform),publisher)
        next_post=await s.get(Post,next_pid);old_time=next_post.scheduled_time
    await posting.publish_post(next_pid)
    publisher.assert_not_awaited()
    async with SessionMaker() as s:
        next_post=await s.get(Post,next_pid)
        assert next_post.status is PostStatus.scheduled and next_post.attempts==0 and next_post.external_ref is None
        assert next_post.scheduled_time>old_time
        assert 'Сверяем уже отправленный ролик' in next_post.error_message


async def test_link_read_budget_allows_normal_mobile_round_trip(monkeypatch):
    from app.services import vmos_phone_tiktok as tt
    phone=tt.TikTokPhone(object(),'PAD','fixture')
    phone._share_url=AsyncMock(return_value='https://www.tiktok.com/@fixture/video/123')
    original=tt.asyncio.timeout;requested=[]
    def timeout(seconds):requested.append(seconds);return original(seconds)
    monkeypatch.setattr(tt.asyncio,'timeout',timeout)
    await phone._wait_for_public_url(datetime.now(UTC),'caption')
    from app.services.vmos_publication_review import PHONE_TIMEOUT
    assert requested==[420] and PHONE_TIMEOUT==420


@pytest.mark.parametrize('allow_phone',[False,True])
async def test_active_link_read_keeps_its_progress_and_attempt_count(auth_client,monkeypatch,allow_phone):
    pid,_,pad=await waiting_and_next(auth_client,monkeypatch)
    state={'state':'checking_phone','phone_attempts':1,'next_check_at':datetime.now(UTC).isoformat(),
           'message':'Reading the current result'}
    async with SessionMaker() as s:
        prior=await s.get(Post,pid);prior.stats_json={'publication_confirmation':state}
        prior.error_message=state['message']
        s.add(VmosTask(id=-99991,account_id=prior.account_id,pad_code=pad,
            operation='live_control',phase='publication_link_check',status='processing',
            result_json={'purpose':'automatic_publication_confirmation','post_id':pid}))
        await s.commit()
    from app.services.vmos_publication_review import review_post
    assert not await review_post(pid,allow_phone=allow_phone,respect_due=False)
    async with SessionMaker() as s:
        prior=await s.get(Post,pid)
        assert prior.stats_json['publication_confirmation']==state
        assert prior.error_message==state['message']
