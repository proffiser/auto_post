from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from app.db.base import SessionMaker
from app.db.models import Account,Post,PostStatus,PublishVia,VmosTask
from app.services.publication_queue import refresh_holds
from tests.test_posts import make_account,make_ready_project


@pytest.mark.parametrize('resolved', ['published','cancelled'])
@pytest.mark.parametrize('overdue', [True,False])
async def test_queue_release_preserves_gaps_and_reanchors_overdue_only_once(auth_client,resolved,overdue):
    project=await make_ready_project(auth_client);aid=await make_account(auth_client,'held_queue')
    now=datetime.now(UTC);start=now+timedelta(minutes=-40 if overdue else 40)
    async with SessionMaker() as s:
        account=await s.get(Account,UUID(aid));account.publish_via=PublishVia.vmos
        blocker=Post(account_id=account.id,video_id=int(project),status=PostStatus.pending_review,scheduled_time=now-timedelta(hours=2))
        s.add(blocker);await s.flush()
        head=Post(account_id=account.id,video_id=int(project),status=PostStatus.scheduled,scheduled_time=start)
        tail=Post(account_id=account.id,video_id=int(project),status=PostStatus.scheduled,scheduled_time=start+timedelta(minutes=83,seconds=17))
        s.add_all([head,tail,VmosTask(id=-523,account_id=account.id,post_id=blocker.id,pad_code='PAD',operation='publish_direct',status='uncertain',error_code='SUBMISSION_INCOMPLETE')])
        await s.flush()
        await refresh_holds(s,now=now);await s.commit()
        assert head.stats_json['queue_hold']['blocker_id']==blocker.id
        assert head.scheduled_time==start
        blocker.status=PostStatus(resolved);await s.commit()
        await refresh_holds(s,now=now);await s.commit()
        expected=now+timedelta(minutes=1) if overdue else start
        assert head.scheduled_time.replace(tzinfo=UTC)==expected
        assert tail.scheduled_time-head.scheduled_time==timedelta(minutes=83,seconds=17)
        assert 'queue_hold' not in head.stats_json and head.error_message is None
        assert head.stats_json['queue_hold_history'][-1]['blocker_id']==blocker.id
        await refresh_holds(s,now=now+timedelta(minutes=10));await s.commit()
        assert head.scheduled_time.replace(tzinfo=UTC)==expected


@pytest.mark.parametrize('enabled',[True,False])
async def test_held_queue_does_not_starve_other_accounts_in_scanner(auth_client,monkeypatch,enabled):
    from unittest.mock import AsyncMock
    from app.services import posting
    from app.core.config import settings
    project=await make_ready_project(auth_client)
    aid=await make_account(auth_client,'many_held');other_id=await make_account(auth_client,'healthy_due')
    now=datetime.now(UTC)
    async with SessionMaker() as s:
        account=await s.get(Account,UUID(aid));account.publish_via=PublishVia.vmos
        blocker=Post(account_id=account.id,video_id=int(project),status=PostStatus.pending_review,scheduled_time=now-timedelta(days=1))
        s.add(blocker);await s.flush()
        s.add(VmosTask(id=-523,account_id=account.id,post_id=blocker.id,pad_code='PAD',operation='publish_direct',status='uncertain',error_code='SUBMISSION_INCOMPLETE'))
        for offset in range(51):
            s.add(Post(account_id=account.id,video_id=int(project),status=PostStatus.scheduled,scheduled_time=now-timedelta(hours=2,minutes=offset)))
        other=Post(account_id=UUID(other_id),video_id=int(project),status=PostStatus.scheduled,scheduled_time=now-timedelta(minutes=1))
        s.add(other);await s.commit()
        expected=other.id
    monkeypatch.setattr(settings,'posting_enabled',enabled)
    enqueue=AsyncMock();monkeypatch.setattr(posting,'enqueue',enqueue)
    monkeypatch.setattr(posting.warmup,'allowed_now',AsyncMock(return_value=True))
    await posting.scan_due_posts()
    if enabled:
        enqueue.assert_awaited_once_with('posting',post_id=expected)
    else:
        enqueue.assert_not_awaited()
        async with SessionMaker() as s:
            held=await s.scalar(__import__('sqlalchemy').select(Post).where(Post.account_id==UUID(aid),Post.status==PostStatus.scheduled).limit(1))
            assert not (held.stats_json or {}).get('queue_hold')
