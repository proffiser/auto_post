"""Queued profile edits must wait without owning or interrupting the phone."""
from datetime import UTC, datetime, timedelta
from uuid import UUID
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.db.base import SessionMaker
from app.db.models import Account, VmosTask, Video, Post, PostStatus
from app.services import vmos_profile_queue as queue


@pytest.fixture(autouse=True)
def isolated_queue(tmp_path, monkeypatch):
    directory = tmp_path / 'profile-requests'
    directory.mkdir()
    monkeypatch.setattr(queue, '_root', lambda: directory)


async def account_and_busy_phone(client):
    response = await client.post('/accounts', json={
        'platform': 'tiktok', 'username': 'queued_profile', 'password': 'synthetic',
        'vmosPadCode': 'PAD-PROFILE-QUEUE', 'publishVia': 'browser',
    })
    assert response.status_code == 201, response.text
    account_id = UUID(response.json()['id'])
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        account.vmos_android_user_id = 14
        account.vmos_manual_login_verified_at = datetime.now(UTC)
        session.add(VmosTask(id=-999, account_id=account_id, pad_code=account.vmos_pad_code,
                             operation='warmup_direct', status='processing'))
        await session.commit()
    return account_id, f'/accounts/{account_id}/vmos'


@pytest.mark.asyncio
async def test_waiting_request_survives_polling_and_dispatches_once_after_phone_release(auth_client, monkeypatch):
    from app.api.routes import vmos
    account_id, base = await account_and_busy_phone(auth_client)
    seen = []

    async def apply(task_id, pad, handle, *args):
        seen.append((task_id, pad, handle))
        async with SessionMaker() as session:
            task = await session.get(VmosTask, task_id)
            assert task.status == 'processing'
            assert task.created_at.replace(tzinfo=UTC) > datetime.now(UTC)-timedelta(seconds=10)
            task.status = 'success'
            task.finished_at = datetime.now(UTC)
            await session.commit()

    monkeypatch.setattr(vmos, '_apply_profile', apply)
    response = await auth_client.post(base+'/profile', json={'bio': 'New profile bio'})
    assert response.status_code == 200, response.text
    request_id = response.json()['task_id']
    assert response.json()['status'] == 'waiting_device'
    saved = queue._read(request_id)
    saved['created_at'] = (datetime.now(UTC)-timedelta(hours=1)).isoformat()
    queue._write(saved)
    status = await auth_client.get(base+f'/tasks/{request_id}')
    assert status.json()['status'] == 'waiting_device'
    assert (await auth_client.get(base+'/profile-task')).json()['task_id'] == request_id
    await queue.dispatch(request_id)
    assert seen == []
    async with SessionMaker() as session:
        assert await session.get(VmosTask, request_id) is None
        assert (await session.get(Account, account_id)).profile_bio is None
        busy = await session.get(VmosTask, -999)
        busy.status = 'success'
        busy.finished_at = datetime.now(UTC)
        await session.commit()
    await queue.dispatch(request_id)
    await queue.dispatch(request_id)
    assert seen == [(request_id, 'PAD-PROFILE-QUEUE', 'queued_profile')]
    assert queue._read(request_id) is None
    assert (await auth_client.get(base+f'/tasks/{request_id}')).json()['status'] == 'success'


@pytest.mark.asyncio
async def test_duplicate_submission_is_idempotent_and_different_payload_is_not_silently_replaced(auth_client):
    _, base = await account_and_busy_phone(auth_client)
    first = await auth_client.post(base+'/profile', json={'bio': 'First bio'})
    duplicate = await auth_client.post(base+'/profile', json={'bio': ' First bio '})
    assert duplicate.json()['task_id'] == first.json()['task_id']
    changed = await auth_client.post(base+'/profile', json={'bio': 'Different bio'})
    assert changed.status_code == 409
    assert queue._read(first.json()['task_id'])['payload']['bio'] == 'First bio'


@pytest.mark.asyncio
async def test_binding_change_stops_queued_edit_before_any_phone_action(auth_client, monkeypatch):
    from app.api.routes import vmos
    account_id, base = await account_and_busy_phone(auth_client)
    apply = AsyncMock()
    monkeypatch.setattr(vmos, '_apply_profile', apply)
    response = await auth_client.post(base+'/profile', json={'nickname': 'New name'})
    request_id = response.json()['task_id']
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        account.vmos_android_user_id = 15
        await session.commit()
    await queue.dispatch(request_id)
    state = (await auth_client.get(base+f'/tasks/{request_id}')).json()
    assert state['status'] == 'failed' and state['error_code'] == 'PROFILE_BINDING_CHANGED'
    assert (await auth_client.get(base+'/profile-task')).json()['status'] == 'failed'
    apply.assert_not_called()


@pytest.mark.asyncio
async def test_invalid_input_is_rejected_before_queueing_even_when_phone_is_busy(auth_client):
    _, base = await account_and_busy_phone(auth_client)
    response = await auth_client.post(base+'/profile', json={'username': 'bad username'})
    assert response.status_code == 422
    assert queue._requests() == []


@pytest.mark.asyncio
async def test_cancelled_request_is_not_dispatched_or_lost_when_scanner_restarts(auth_client, monkeypatch):
    from app.api.routes import vmos
    _, base = await account_and_busy_phone(auth_client)
    apply = AsyncMock()
    monkeypatch.setattr(vmos, '_apply_profile', apply)
    response = await auth_client.post(base+'/profile', json={'bio': 'Deferred bio'})
    request_id = response.json()['task_id']
    enqueue = AsyncMock()
    monkeypatch.setattr(queue.tasks, 'enqueue', enqueue)
    await queue.scan()
    enqueue.assert_awaited_once_with('vmos_profile_queue', request_id=request_id)
    cancelled = await auth_client.post(base+f'/profile-queue/{request_id}/cancel')
    assert cancelled.json()['status'] == 'cancelled'
    await queue.dispatch(request_id)
    assert (await auth_client.get(base+f'/tasks/{request_id}')).json()['status'] == 'cancelled'
    apply.assert_not_called()


@pytest.mark.asyncio
async def test_upcoming_publication_keeps_profile_waiting_without_rescheduling_posts(auth_client, monkeypatch):
    from app.api.routes import vmos
    account_id, base = await account_and_busy_phone(auth_client)
    apply = AsyncMock()
    monkeypatch.setattr(vmos, '_apply_profile', apply)
    response = await auth_client.post(base+'/profile', json={'bio': 'Wait for publication'})
    request_id = response.json()['task_id']
    planned = datetime.now(UTC)+timedelta(minutes=5)
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        busy = await session.get(VmosTask, -999)
        busy.status = 'success'
        video = Video(user_id=account.user_id, name='Scheduled source')
        session.add(video)
        await session.flush()
        post = Post(account_id=account_id, video_id=video.id,
                    status=PostStatus.scheduled, scheduled_time=planned)
        session.add(post)
        await session.commit()
        post_id = post.id
    await queue.dispatch(request_id)
    assert queue._read(request_id)['status'] == 'waiting_device'
    apply.assert_not_called()
    async with SessionMaker() as session:
        assert (await session.get(Post, post_id)).scheduled_time.replace(tzinfo=UTC) == planned


@pytest.mark.asyncio
async def test_committed_phone_task_is_never_replayed_after_worker_restart(auth_client, monkeypatch):
    from app.api.routes import vmos
    account_id, base = await account_and_busy_phone(auth_client)
    apply = AsyncMock()
    monkeypatch.setattr(vmos, '_apply_profile', apply)
    response = await auth_client.post(base+'/profile', json={'bio': 'Already attempted'})
    request_id = response.json()['task_id']
    async with SessionMaker() as session:
        session.add(VmosTask(id=request_id, account_id=account_id,
                             pad_code='PAD-PROFILE-QUEUE', operation='profile_direct',
                             status='failed', error_code='PROFILE_FIELD_UNCONFIRMED'))
        await session.commit()
    await queue.dispatch(request_id)
    assert queue._read(request_id) is None
    assert (await auth_client.get(base+f'/tasks/{request_id}')).json()['status'] == 'failed'
    apply.assert_not_called()
