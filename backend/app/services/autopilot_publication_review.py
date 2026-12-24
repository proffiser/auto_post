"""Request a bounded read of an existing send through the common reviewer."""
from datetime import timedelta

from sqlalchemy import select

from app.core.errors import Invalid
from app.db.models import Account, Platform, Post, PostStatus, VmosTask, utcnow
from app.db.autopilot_models import AutoCreativePlacement


async def _record(session, flow, placement, post, now):
    account = await session.get(Account, post.account_id)
    job = await session.scalar(select(VmosTask).where(VmosTask.post_id == post.id))
    if (account is None or account.user_id != flow.user_id
            or account.id != placement.account_id
            or account.platform not in (Platform.instagram, Platform.tiktok)
            or not account.vmos_pad_code or account.publish_via.value != 'vmos'
            or job is None or job.account_id != account.id
            or job.pad_code != account.vmos_pad_code
            or post.external_ref != f'vmos:{job.id}'):
        raise Invalid('Привязка отправки не подтверждена. Нужна проверка оператора', 'PUBLICATION_REVIEW_BINDING_REQUIRED')
    from app.services.metric_refresh import moment
    sent = moment(post.actual_time)
    if sent is None or sent < now - timedelta(days=7):
        raise Invalid('Эта отправка требует ручной сверки конкретного ролика', 'PUBLICATION_REVIEW_WINDOW_EXPIRED')
    data = dict(post.stats_json or {})
    review = dict(data.get('publication_confirmation') or {})
    manual = data.get('manual_publication_reconciliation') or {}
    if manual.get('result') == 'NOT_FOUND_IN_PROFILE':
        raise Invalid('Ролик уже проверен оператором и не найден. Повторная отправка не запускается', 'PUBLICATION_ALREADY_INSPECTED')
    if int(review.get('phone_attempts') or 0) >= 3 and review.get('state') != 'checking_phone':
        raise Invalid('Три автоматические сверки уже выполнены. Нужна ручная проверка', 'PUBLICATION_REVIEW_EXHAUSTED')
    return data, review


async def request(session, flow, item):
    placements = list(await session.scalars(select(AutoCreativePlacement).where(
        AutoCreativePlacement.flow_id == flow.id,
        AutoCreativePlacement.item_id == item.id,
        AutoCreativePlacement.post_id.is_not(None),
    ).order_by(AutoCreativePlacement.post_id)))
    pending = []
    found = False
    now = utcnow()
    # Validate the whole item before changing any of its account placements.
    for placement in placements:
        post = await session.get(Post, placement.post_id, with_for_update=True)
        if post is None or post.status is not PostStatus.pending_review:
            continue
        found = True
        data, review = await _record(session, flow, placement, post, now)
        if review.get('state') == 'checking_phone':
            continue
        if review.get('requested_at') and review.get('state') == 'waiting_phone':
            continue
        pending.append((post, data, review))
    if not found:
        return False
    for post, data, review in pending:
        # A durable intent only. Existing workers own leases, evidence checks,
        # attempt limits and the final decision. Never call upload here.
        post.stats_json = {**data, 'publication_confirmation': {**review,
            'state': 'waiting_phone', 'next_check_at': now.isoformat(),
            'requested_at': now.isoformat(), 'request_origin': 'autopilot_operator',
            'message': 'Запрошена сверка публикации без повторной отправки видео.',
        }}
    if pending:
        from app.services.autopilot_orchestrator import event
        event(flow, 'Запрошена сверка публикации. Видео повторно не отправляется', item=item)
    return True


async def sync(session, flow, items, rows):
    """Keep publication exceptions until every send of this item is resolved."""
    from app.services.autopilot_exceptions import report, resolve
    grouped = {}
    for distribution, post in rows:
        grouped.setdefault(distribution.item_id, []).append(post)
    for item_id, posts in grouped.items():
        item = items.get(item_id)
        if item is None:
            continue
        issues = [post for post in posts if post.status in (PostStatus.pending_review, PostStatus.failed)]
        if not issues:
            await resolve(session, flow, item=item, code='PUBLICATION_REVIEW_REQUIRED')
            continue
        retry = True
        for post in issues:
            placement = await session.scalar(select(AutoCreativePlacement).where(
                AutoCreativePlacement.post_id == post.id, AutoCreativePlacement.flow_id == flow.id,
                AutoCreativePlacement.item_id == item_id))
            if post.status is not PostStatus.pending_review or placement is None:
                retry = False
                break
            try:
                _, review = await _record(session, flow, placement, post, utcnow())
                if review.get('state') == 'checking_phone':
                    retry = False
            except Invalid:
                retry = False
                break
        await report(session, flow, 'PUBLICATION_REVIEW_REQUIRED',
            'Отправку ролика нужно проверить. Повторная публикация автоматически не запускается.',
            item=item, category='PUBLICATION', retry=retry,
            action='Запросить сверку без повторной отправки' if retry else 'Сверить фактическую публикацию на аккаунте')
