"""Opening a selected account must preserve identity and exclusive phone access."""
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.db.base import SessionMaker
from app.db.models import Account, Post, PostStatus, VmosTask
from app.db.onboarding_models import AppInstance, OnboardingDevice
from app.db.tiktok_onboarding_models import TikTokOnboardingAccount
from app.services import vmos_tasks, vmos_tiktok
from app.services.vmos_profile_phone import TikTokAccountMismatch
from app.services.vmos_phone_instagram import InstagramSecurityChallenge, InstagramAccountMissing
from tests.test_tiktok_onboarding import imported
from tests.test_stats import make_published


async def bound_account(client, platform="tiktok"):
    response = await client.post('/accounts', json={
        'platform': platform, 'username': 'view_selected', 'password': 'Synthetic',
        'vmosPadCode': 'VIEW-PAD', 'publishVia': 'browser',
    })
    assert response.status_code == 201, response.text
    aid = UUID(response.json()['id'])
    async with SessionMaker() as s:
        account = await s.get(Account, aid)
        account.vmos_android_user_id = 14
        account.vmos_app_package = 'com.qa.tiktok' if platform == 'tiktok' else 'com.instagram.android'
        await s.commit()
    return aid


def phone_guard(monkeypatch, failure=None, editor=False):
    calls = []
    back = AsyncMock()
    @asynccontextmanager
    async def client(): yield object()
    class Guard:
        def __init__(self, _client, pad, handle, **options):
            assert pad == 'VIEW-PAD' and handle == 'view_selected'
            calls.append(options)
            self.profile = SimpleNamespace(back=back)
        async def verify_account(self, **options):
            assert not options.get('allow_switch', False)
            async with SessionMaker() as s:
                tasks = list(await s.scalars(select(VmosTask)))
                assert any(t.operation == 'open_profile' and t.status == 'processing' for t in tasks)
                assert not any(t.operation == 'live_control' for t in tasks)
            if failure: raise failure
            return editor
    monkeypatch.setattr(vmos_tiktok, 'client', client)
    monkeypatch.setattr(vmos_tasks, 'TikTokPhone', Guard)
    monkeypatch.setattr(vmos_tasks, 'InstagramPhone', Guard)
    return calls, back


async def start_view(client, aid, request=None):
    return await client.post(f'/accounts/{aid}/vmos/open?hold_for_view=true&request_id={request or uuid4()}')


@pytest.mark.parametrize('platform', ['tiktok', 'instagram'])
async def test_verified_view_handoff_is_owned_idempotent_and_releases(auth_client, monkeypatch, platform):
    aid = await bound_account(auth_client, platform)
    calls, _ = phone_guard(monkeypatch)
    request = uuid4()
    started = await start_view(auth_client, aid, request)
    assert started.status_code == 200, started.text
    task_id = started.json()['task_id']
    task = (await auth_client.get(f'/accounts/{aid}/vmos/tasks/{task_id}')).json()
    assert task['status'] == 'success' and task['result']['account_opened']
    assert task['result']['username'] == 'view_selected'
    lease_id = task['result']['lease_id']
    repeated = await start_view(auth_client, aid, request)
    assert repeated.json()['task_id'] == task_id and len(calls) == 1
    assert calls[0]['android_user_id'] == 14
    assert (await start_view(auth_client, aid)).status_code == 409
    assert (await auth_client.post(f'/accounts/{aid}/vmos/live/control/{lease_id}/heartbeat')).status_code == 200
    async with SessionMaker() as s:
        lease = await s.get(VmosTask, int(lease_id))
        assert lease.status == 'processing' and lease.operation == 'live_control'
        assert lease.result_json['purpose'] == 'account_view'
        assert len(list(await s.scalars(select(VmosTask).where(VmosTask.status == 'processing')))) == 1
    await auth_client.post(f'/accounts/{aid}/vmos/live/control/{lease_id}/release')
    assert (await auth_client.get(f'/accounts/{aid}/vmos/live/status')).json()['busy'] is False


@pytest.mark.parametrize('failure', [TikTokAccountMismatch('other_account'), TimeoutError()])
async def test_failure_never_creates_verified_view(auth_client, monkeypatch, failure):
    aid = await bound_account(auth_client)
    calls, _ = phone_guard(monkeypatch, failure)
    response = await start_view(auth_client, aid)
    task = (await auth_client.get(f'/accounts/{aid}/vmos/tasks/{response.json()["task_id"]}')).json()
    assert task['status'] == 'failed' and not (task.get('result') or {}).get('lease_id')
    assert len(calls) == 1
    assert (await auth_client.get(f'/accounts/{aid}/vmos/live/status')).json()['busy'] is False


async def test_opening_returns_from_verified_editor_to_profile(auth_client, monkeypatch):
    aid = await bound_account(auth_client)
    _, back = phone_guard(monkeypatch, editor=True)
    assert (await start_view(auth_client, aid)).status_code == 200
    back.assert_awaited_once()


async def test_instagram_challenge_opens_manual_view_without_login_proof(auth_client,monkeypatch):
    aid=await bound_account(auth_client,'instagram')
    async with SessionMaker() as s:
        a=await s.get(Account,aid);a.vmos_manual_login_verified_at=datetime.now(UTC);await s.commit()
    calls,_=phone_guard(monkeypatch,InstagramSecurityChallenge())
    request=uuid4();started=await start_view(auth_client,aid,request)
    assert started.status_code==200,started.text
    task=(await auth_client.get(f'/accounts/{aid}/vmos/tasks/{started.json()["task_id"]}')).json()
    assert task['status']=='uncertain' and task['error_code']=='INSTAGRAM_SECURITY_CHALLENGE'
    result=task['result']
    assert result['app_instance_opened'] is True and result['manual_verification_required'] is True
    assert result['account_opened'] is False and result['session_verified'] is False
    assert result['android_user_id']==14 and result['username']=='view_selected'
    lease_id=result['lease_id']
    assert (await auth_client.post(f'/accounts/{aid}/vmos/live/control/{lease_id}/heartbeat')).status_code==200
    repeat=await start_view(auth_client,aid,request)
    assert repeat.json()['task_id']==started.json()['task_id'] and len(calls)==1
    async with SessionMaker() as s:
        a=await s.get(Account,aid)
        assert a.vmos_manual_login_verified_at is None
        assert not await vmos_tasks.has_current_login(s,a)
        assert len(list(await s.scalars(select(VmosTask).where(VmosTask.status=='processing'))))==1
    await auth_client.post(f'/accounts/{aid}/vmos/live/control/{lease_id}/release')
    assert (await auth_client.get(f'/accounts/{aid}/vmos/live/status')).json()['busy'] is False


@pytest.mark.parametrize('failure',[InstagramAccountMissing('wrong clone'),TimeoutError()])
async def test_instagram_unconfirmed_clone_never_opens_manual_view(auth_client,monkeypatch,failure):
    aid=await bound_account(auth_client,'instagram');phone_guard(monkeypatch,failure)
    started=await start_view(auth_client,aid)
    task=(await auth_client.get(f'/accounts/{aid}/vmos/tasks/{started.json()["task_id"]}')).json()
    assert task['status']=='failed' and not task.get('result',{}).get('lease_id')


@pytest.mark.parametrize('binding_changed',[False,True])
async def test_managed_instagram_device_approval_opens_exact_copy_without_authentication(auth_client,monkeypatch,binding_changed):
    from app.db.onboarding_models import InstagramAccount,AccountImportBatch,CredentialSecret
    from app.services import vmos_android_profiles
    aid=await bound_account(auth_client,'instagram')
    async with SessionMaker() as s:
        a=await s.get(Account,aid)
        d=OnboardingDevice(user_id=a.user_id,device_name='QA',provider_ref='VIEW-PAD')
        batch=AccountImportBatch(user_id=a.user_id,file_name='synthetic.txt')
        secret=CredentialSecret(user_id=a.user_id,kind='TOTP',ciphertext='synthetic-unused')
        s.add_all([d,batch,secret]);await s.flush()
        slot=AppInstance(user_id=a.user_id,device_id=d.id,platform='instagram',package_name='com.instagram.android',android_user_id=14,assigned_account_id=aid,status='NEEDS_ATTENTION')
        s.add(slot);await s.flush();sid=slot.id
        s.add(InstagramAccount(id=aid,user_id=a.user_id,batch_id=batch.id,username='view_selected',password_secret_id=secret.id,totp_secret_id=secret.id,device_id=d.id,app_instance_id=slot.id,status='NEEDS_ATTENTION',auth_status='DEVICE_APPROVAL_REQUIRED'))
        await s.commit()
    calls,_=phone_guard(monkeypatch)
    async def launch(_client,pad,android_user,package):
        assert (pad,android_user,package)==('VIEW-PAD',14,'com.instagram.android')
        if binding_changed:
            async with SessionMaker() as s:
                slot=await s.get(AppInstance,sid);slot.android_user_id=15;await s.commit()
    opened=AsyncMock(side_effect=launch)
    monkeypatch.setattr(vmos_android_profiles,'open_profile',opened)
    started=await start_view(auth_client,aid)
    assert started.status_code==200,started.text
    task=(await auth_client.get(f'/accounts/{aid}/vmos/tasks/{started.json()["task_id"]}')).json()
    opened.assert_awaited_once();assert calls==[]
    if binding_changed:
        assert task['status']=='failed' and task['error_code']=='BINDING_CHANGED'
        assert not task.get('result',{}).get('lease_id')
    else:
        assert task['status']=='uncertain' and task['error_code']=='INSTAGRAM_SECURITY_CHALLENGE'
        result=task['result'];assert result['app_instance_opened'] and not result['session_verified'] and not result['account_opened']
        assert result['android_user_id']==14
        assert (await auth_client.post(f'/accounts/{aid}/vmos/live/control/{result["lease_id"]}/heartbeat')).status_code==200
        await auth_client.post(f'/accounts/{aid}/vmos/live/control/{result["lease_id"]}/release')
    async with SessionMaker() as s:
        a=await s.get(Account,aid);assert a.vmos_manual_login_verified_at is None


async def test_shared_instagram_challenge_does_not_claim_selected_identity(auth_client,monkeypatch):
    aid=await bound_account(auth_client,'instagram')
    async with SessionMaker() as s:
        a=await s.get(Account,aid);a.vmos_android_user_id=0;await s.commit()
    phone_guard(monkeypatch,InstagramSecurityChallenge())
    started=await start_view(auth_client,aid)
    task=(await auth_client.get(f'/accounts/{aid}/vmos/tasks/{started.json()["task_id"]}')).json()
    assert task['status']=='failed' and task['error_code']=='INSTAGRAM_SECURITY_CHALLENGE'
    assert not task.get('result',{}).get('lease_id')


async def test_upcoming_publication_keeps_its_time_and_phone_priority(auth_client, monkeypatch):
    aid = await bound_account(auth_client)
    await make_published(auth_client, str(aid), count=1)
    due = datetime.now(UTC) + timedelta(minutes=2)
    async with SessionMaker() as s:
        post = await s.scalar(select(Post))
        post.status = PostStatus.scheduled; post.scheduled_time = due
        pid = post.id; await s.commit()
    calls, _ = phone_guard(monkeypatch)
    response = await start_view(auth_client, aid)
    assert response.status_code == 409 and response.json()['code'] == 'VMOS_DEVICE_BUSY'
    assert calls == []
    async with SessionMaker() as s:
        post = await s.get(Post, pid)
        assert post.status == PostStatus.scheduled and post.scheduled_time.replace(tzinfo=UTC) == due


@pytest.mark.parametrize('error,previous_status,current_status,previous_after,other_account,active_task,busy',[
    ('SUBMISSION_INCOMPLETE','pending_review','scheduled',False,False,False,False),
    ('DRAFT_SAVED_ONLY','pending_review','scheduled',False,False,False,False),
    ('SCREEN_UNAVAILABLE','pending_review','scheduled',False,False,False,True),
    ('SUBMISSION_INCOMPLETE','published','scheduled',False,False,False,True),
    ('SUBMISSION_INCOMPLETE','pending_review','publishing',False,False,False,True),
    ('SUBMISSION_INCOMPLETE','pending_review','scheduled',True,False,False,True),
    ('SUBMISSION_INCOMPLETE','pending_review','scheduled',False,True,False,True),
    ('SUBMISSION_INCOMPLETE','pending_review','scheduled',False,False,True,True),
])
async def test_only_genuinely_blocked_tail_releases_manual_view_priority(auth_client,monkeypatch,error,previous_status,current_status,previous_after,other_account,active_task,busy):
    aid=await bound_account(auth_client,'instagram')
    created=await auth_client.post('/accounts',json={'platform':'instagram','username':'due_publisher','password':'Synthetic','vmosPadCode':'VIEW-PAD','publishVia':'browser'})
    assert created.status_code==201
    publisher=UUID(created.json()['id'])
    await make_published(auth_client,str(publisher),count=2)
    due=datetime.now(UTC)+timedelta(minutes=2)
    async with SessionMaker() as s:
        previous,current=list(await s.scalars(select(Post).order_by(Post.id)))
        previous.status=PostStatus(previous_status);previous.scheduled_time=due+timedelta(minutes=1 if previous_after else -60)
        current.status=PostStatus(current_status);current.scheduled_time=due
        if other_account:previous.account_id=aid
        s.add(VmosTask(id=-4100,account_id=previous.account_id,post_id=previous.id,pad_code='VIEW-PAD',operation='publish_direct',status='uncertain',error_code=error))
        if active_task:s.add(VmosTask(id=-4200,account_id=aid,pad_code='VIEW-PAD',operation='warmup_direct',status='processing'))
        await s.commit();before=[(p.id,p.status,p.scheduled_time) for p in (previous,current)]
    calls,_=phone_guard(monkeypatch)
    availability=(await auth_client.get(f'/accounts/{aid}/vmos/live/status')).json()
    assert availability['busy'] is busy
    result=await start_view(auth_client,aid)
    if busy:
        assert result.status_code==409 and calls==[]
    else:
        assert availability['estimateKind']=='free'
        assert result.status_code==200,result.text
        task=(await auth_client.get(f'/accounts/{aid}/vmos/tasks/{result.json()["task_id"]}')).json()
        lease=task['result']['lease_id']
        assert (await auth_client.post(f'/accounts/{aid}/vmos/live/control/{lease}/heartbeat')).status_code==200
        await auth_client.post(f'/accounts/{aid}/vmos/live/control/{lease}/release')
    async with SessionMaker() as s:
        after=[(p.id,p.status,p.scheduled_time) for p in await s.scalars(select(Post).order_by(Post.id))]
    normalize=lambda rows:[(pid,status,at.replace(tzinfo=UTC) if at.tzinfo is None else at) for pid,status,at in rows]
    assert normalize(after)==normalize(before)


async def test_managed_account_uses_exact_assignment_and_rejects_stale_binding(auth_client, monkeypatch):
    batch = await imported(auth_client)
    aid = UUID(batch['accounts'][0]['id'])
    async with SessionMaker() as s:
        account = await s.get(Account, aid); managed = await s.get(TikTokOnboardingAccount, aid)
        account.login = 'view_selected'; account.vmos_pad_code = 'VIEW-PAD'
        account.vmos_android_user_id = 14; account.vmos_app_package = 'com.qa.tiktok'
        device = OnboardingDevice(user_id=account.user_id, device_name='QA', provider_ref='VIEW-PAD')
        s.add(device); await s.flush()
        slot = AppInstance(user_id=account.user_id, device_id=device.id, platform='tiktok',
                           package_name='com.qa.tiktok', android_user_id=14, assigned_account_id=aid)
        s.add(slot); await s.flush()
        managed.device_id = device.id; managed.app_instance_id = slot.id
        await s.commit()
    calls, _ = phone_guard(monkeypatch)
    response = await start_view(auth_client, aid)
    assert response.status_code == 200, response.text
    task = (await auth_client.get(f'/accounts/{aid}/vmos/tasks/{response.json()["task_id"]}')).json()
    assert task['status'] == 'success' and len(calls) == 1
    await auth_client.post(f'/accounts/{aid}/vmos/live/control/{task["result"]["lease_id"]}/release')
    async with SessionMaker() as s:
        account = await s.get(Account, aid); account.vmos_android_user_id = 15; await s.commit()
    response = await start_view(auth_client, aid)
    assert response.status_code == 409 and response.json()['code'] == 'BINDING_CHANGED'
    assert len(calls) == 1
