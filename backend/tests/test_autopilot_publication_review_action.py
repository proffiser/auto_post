"""An exception action queues evidence review; it cannot resend a video."""
from datetime import timedelta

import pytest
from sqlalchemy import select, func

from app.db.base import SessionMaker
from app.db.models import Account, Post, PostStatus, PublishVia, StudioOutput, VmosTask, utcnow
from app.db.auto_creative_models import CreativeFlow, CreativeDistribution, FlowItem
from app.db.autopilot_models import AutoCreativePlacement
from app.services.autopilot_actions import publish_placement
from test_autopilot_publishing import publication_fixture


async def pending_fixture(client, monkeypatch):
    data = await publication_fixture(client, monkeypatch)
    async with SessionMaker() as session:
        flow = await session.get(CreativeFlow, data['flow'])
        placement = await session.get(AutoCreativePlacement, data['placement'])
        await publish_placement(session, flow, placement)
        post = await session.get(Post, placement.post_id)
        account = await session.get(Account, post.account_id)
        account.publish_via = PublishVia.vmos
        account.vmos_pad_code = 'fixture-phone'
        post.status = PostStatus.pending_review
        post.actual_time = utcnow() - timedelta(minutes=10)
        post.external_ref = 'vmos:-991'
        post.stats_json = {'views': None, 'publication_confirmation': {
            'state': 'manual_review', 'phone_attempts': 1,
            'last_checked_at': '2026-12-01T10:00:00+00:00', 'next_check_at': None,
        }}
        session.add(VmosTask(id=-991, account_id=account.id, pad_code=account.vmos_pad_code,
            operation='publish', status='uncertain', phase='submit_acknowledged', post_id=post.id))
        flow.status = 'PAUSED'
        await session.commit()
        return {**data, 'post': post.id, 'sent': post.actual_time,
                'scheduled': post.scheduled_time}


async def fix(client, item_id):
    return await client.post('/auto-creatives/items/bulk-action', json={
        'itemIds': [str(item_id)], 'action': 'auto-fix'})


async def test_paused_flow_can_request_read_only_review_without_republishing(auth_client, monkeypatch):
    data = await pending_fixture(auth_client, monkeypatch)
    for _ in range(2):
        response = await fix(auth_client, data['item'])
        assert response.status_code == 200 and response.json()['items'][0]['ok'], response.text
        async with SessionMaker() as session:
            post = await session.get(Post, data['post'])
            review = post.stats_json['publication_confirmation']
            assert post.status is PostStatus.pending_review and post.post_url is None
            from app.services.metric_refresh import moment
            assert post.external_ref == 'vmos:-991' and moment(post.actual_time) == moment(data['sent'])
            assert moment(post.scheduled_time) == moment(data['scheduled'])
            assert review['state'] == 'waiting_phone' and review['phone_attempts'] == 1
            assert review['last_checked_at'] == '2026-12-01T10:00:00+00:00'
            assert review['requested_at'] == review['next_check_at']
            assert post.stats_json['views'] is None
            if _ == 0:
                first = dict(review)
            else:
                assert review == first
            assert (await session.get(CreativeFlow, data['flow'])).status == 'PAUSED'
            for model in (Post, CreativeDistribution, AutoCreativePlacement, VmosTask, StudioOutput):
                assert await session.scalar(select(func.count()).select_from(model)) == 1


@pytest.mark.parametrize('fault', ['exhausted', 'wrong_job', 'wrong_phone', 'old', 'inspected'])
async def test_unsafe_review_is_refused_without_changing_send(auth_client, monkeypatch, fault):
    data = await pending_fixture(auth_client, monkeypatch)
    async with SessionMaker() as session:
        post = await session.get(Post, data['post'])
        record = dict(post.stats_json)
        if fault == 'exhausted':
            record['publication_confirmation'] = {**record['publication_confirmation'], 'phone_attempts': 3}
        elif fault == 'wrong_job':
            post.external_ref = 'vmos:-992'
        elif fault == 'wrong_phone':
            (await session.get(VmosTask, -991)).pad_code = 'other-phone'
        elif fault == 'old':
            post.actual_time = utcnow() - timedelta(days=8)
        else:
            record['manual_publication_reconciliation'] = {'result': 'NOT_FOUND_IN_PROFILE'}
        post.stats_json = record
        await session.commit()
        before = dict(record)
    response = await fix(auth_client, data['item'])
    assert response.status_code == 200 and not response.json()['items'][0]['ok'], response.text
    async with SessionMaker() as session:
        post = await session.get(Post, data['post'])
        assert post.stats_json == before and post.status is PostStatus.pending_review
        assert await session.scalar(select(func.count()).select_from(Post)) == 1


async def test_in_progress_review_is_idempotent(auth_client, monkeypatch):
    data = await pending_fixture(auth_client, monkeypatch)
    async with SessionMaker() as session:
        post = await session.get(Post, data['post'])
        record = {**post.stats_json, 'publication_confirmation': {'state': 'checking_phone', 'phone_attempts': 2}}
        post.stats_json = record
        await session.commit()
    response = await fix(auth_client, data['item'])
    assert response.json()['items'][0]['ok']
    async with SessionMaker() as session:
        assert (await session.get(Post, data['post'])).stats_json == record


async def test_review_action_validates_all_item_owners_before_mutation(auth_client, monkeypatch):
    from uuid import uuid4
    data = await pending_fixture(auth_client, monkeypatch)
    response = await auth_client.post('/auto-creatives/items/bulk-action', json={
        'itemIds': [str(data['item']), str(uuid4())], 'action': 'auto-fix'})
    assert response.status_code == 404
    async with SessionMaker() as session:
        assert (await session.get(Post, data['post'])).stats_json['publication_confirmation']['state'] == 'manual_review'


async def test_publication_exception_and_calendar_follow_actual_post_state(auth_client, monkeypatch):
    from app.db.autopilot_models import AutoCreativeException
    from app.services.auto_creatives import sync_performance
    from app.services.autopilot_views import calendar, content
    data = await pending_fixture(auth_client, monkeypatch)
    async with SessionMaker() as session:
        flow = await session.get(CreativeFlow, data['flow'])
        await sync_performance(session, flow)
        exception = await session.scalar(select(AutoCreativeException).where(
            AutoCreativeException.error_code == 'PUBLICATION_REVIEW_REQUIRED'))
        assert exception.status == 'OPEN' and exception.retry_allowed
        assert (await calendar(session, flow))['items'][0]['userStatus'] == 'Требует внимания'
        review_items = (await content(session, flow, 'review'))['items']
        assert len(review_items) == 1 and review_items[0]['userStatus'] == 'Требует внимания'
        post = await session.get(Post, data['post'])
        post.status = PostStatus.published
        post.post_url = 'https://www.instagram.com/reel/FixtureMedia/'
        await sync_performance(session, flow)
        assert exception.status == 'RESOLVED'
        assert (await calendar(session, flow))['items'][0]['userStatus'] == 'Опубликовано'
        assert (await session.get(FlowItem, data['item'])).stage == 'PUBLISHED'
        assert (await session.get(FlowItem, data['item'])).error_message is None


async def test_one_unfixable_item_does_not_cancel_other_review_request(auth_client, monkeypatch):
    data = await pending_fixture(auth_client, monkeypatch)
    async with SessionMaker() as session:
        bad = FlowItem(creative_flow_id=data['flow'], kind='IDEA', stage='NEEDS_ATTENTION',
            dedup_key='unfixable-paused', data_json={})
        session.add(bad)
        await session.commit()
        bad_id = bad.id
    response = await auth_client.post('/auto-creatives/items/bulk-action', json={
        'itemIds': [str(data['item']), str(bad_id)], 'action': 'auto-fix'})
    assert response.status_code == 200 and [row['ok'] for row in response.json()['items']] == [True, False]
    async with SessionMaker() as session:
        post = await session.get(Post, data['post'])
        assert post.stats_json['publication_confirmation']['state'] == 'waiting_phone'
        assert post.status is PostStatus.pending_review
