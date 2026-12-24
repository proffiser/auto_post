"""Hold a queue behind an uncertain send without repeatedly moving its dates."""
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.db.models import Account, Post, PostStatus, PublishVia, VmosTask

BLOCKING_ERRORS = ('SUBMISSION_INCOMPLETE', 'DRAFT_SAVED_ONLY',
                   'MUSIC_RIGHTS_CONFIRMATION_REQUIRED', 'PUBLIC_URL_UNAVAILABLE')


def utc(value):
    return value if value.tzinfo else value.replace(tzinfo=UTC)


async def blocker_for(session, post):
    return (await session.execute(select(Post, VmosTask.error_code).join(
        VmosTask, VmosTask.post_id == Post.id).where(
        Post.account_id == post.account_id, Post.id != post.id,
        Post.status == PostStatus.pending_review, Post.scheduled_time < post.scheduled_time,
        VmosTask.error_code.in_(BLOCKING_ERRORS),
    ).order_by(Post.scheduled_time, Post.id).limit(1))).first()


def mark_held(post, blocker, code, now):
    data = post.stats_json or {}
    previous = data.get('queue_hold') or {}
    if previous.get('blocker_id') == blocker.id:
        return
    reason = ('подтверждение прав на музыку' if code == 'MUSIC_RIGHTS_CONFIRMATION_REQUIRED'
              else 'сверка предыдущей публикации')
    message = f'Очередь заблокирована: требуется {reason} #{blocker.id}. Время публикаций сохраняется.'
    old_error = previous.get('previous_error', post.error_message)
    if old_error and old_error.startswith(('Предыдущий ролик не отправлен',
            'Ожидается подтверждение предыдущей публикации', 'Ожидается подтверждение прав на музыку')):
        old_error = None
    post.stats_json = {**data, 'queue_hold': {
        'blocker_id': blocker.id, 'reason_code': code, 'blocked_at': now.isoformat(),
        'scheduled_time': utc(post.scheduled_time).isoformat(),
        'message': message, 'previous_error': old_error,
    }}
    post.error_message = message


async def hold_tail(session, post, blocker, code, *, now=None):
    await session.execute(select(Account.id).where(Account.id == post.account_id).with_for_update())
    rows = await session.scalars(select(Post).where(
        Post.account_id == post.account_id, Post.status == PostStatus.scheduled,
        Post.scheduled_time > blocker.scheduled_time).with_for_update())
    for row in rows:
        mark_held(row, blocker, code, now or datetime.now(UTC))


async def refresh_holds(session, *, now=None):
    """Reconcile holds on a cheap tick; release an overdue queue exactly once."""
    now = now or datetime.now(UTC)
    blocked = await session.scalars(select(Post.account_id).join(VmosTask, VmosTask.post_id == Post.id)
        .join(Account, Account.id == Post.account_id).where(Account.publish_via == PublishVia.vmos,
            Post.status == PostStatus.pending_review, VmosTask.error_code.in_(BLOCKING_ERRORS)))
    held = await session.scalars(select(Post.account_id).where(Post.status == PostStatus.scheduled,
        Post.stats_json['queue_hold']['blocker_id'].as_integer().is_not(None)))
    for account_id in sorted(set(blocked) | set(held), key=str):
        await session.execute(select(Account.id).where(Account.id == account_id).with_for_update())
        rows = list(await session.scalars(select(Post).where(Post.account_id == account_id,
            Post.status == PostStatus.scheduled).order_by(Post.scheduled_time, Post.id).with_for_update()))
        released = []
        for post in rows:
            blocker = await blocker_for(session, post)
            if blocker:
                mark_held(post, blocker[0], blocker[1], now)
                continue
            data = post.stats_json or {}
            hold = data.get('queue_hold') or {}
            if not hold:
                continue
            data = {k: v for k, v in data.items() if k != 'queue_hold'}
            data['queue_hold_history'] = [*(data.get('queue_hold_history') or []),
                {**hold, 'released_at': now.isoformat()}][-5:]
            post.stats_json = data
            if post.error_message == hold.get('message'):
                post.error_message = hold.get('previous_error')
            released.append(post)
        if released and utc(released[0].scheduled_time) <= now:
            shift = now + timedelta(minutes=1) - utc(released[0].scheduled_time)
            for post in released:
                post.scheduled_time += shift

