"""Сбор метрик публикаций (ТЗ 4.1 — без него нечем мерить охват).

Раз в несколько часов проходим по свежим опубликованным роликам аккаунта и
обновляем `posts.stats_json`. Эти же цифры кормят аналитику и пассивный сигнал
теневого бана.

Один вход в браузер на аккаунт, а не на публикацию: логиниться ради каждой
ссылки — лишний риск и лишнее время.
"""

import asyncio
import re
from weakref import WeakValueDictionary,WeakKeyDictionary
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import and_, or_, select, func

from app.core.config import settings
from app.core.logging import db_log
from app.db.base import SessionMaker
from app.db.models import Account, AccountStatus, Platform, Post, PostMetricSnapshot, PostStatus, PublishVia, VmosTask
from app.services.monitoring import credentials
from app.services import postmypost as pmp, tiktok_publisher, vmos_tasks
from app.services.publisher import Account as WebAccount, PublishError, collect_stats, годная_сессия
from app.services.tasks import enqueue, task
from app.services.vmos_tiktok_stats import collect_phone_metrics
from app.services.vmos_instagram_stats import collect_instagram_phone_metrics
from app.services import metric_refresh as refresh
from app.services import web_metrics, tiktok_studio_metrics

MODULE = "stats"

# Метрики собираем у аккаунтов, которые в работе: у забаненного страницы
# всё равно не откроются.
COLLECTED_STATUSES = (AccountStatus.active, AccountStatus.shadow_banned, AccountStatus.warming_up)
TIKTOK_MATCH_TOLERANCE_SECONDS = 300
_public_pools=WeakKeyDictionary()
_observation_locks=WeakValueDictionary()


def observation_lock(post_id):
    lock=_observation_locks.get(post_id)
    if lock is None:
        lock=asyncio.Lock();_observation_locks[post_id]=lock
    return lock


def public_slots():
    loop=asyncio.get_running_loop()
    pool=_public_pools.get(loop)
    if pool is None:
        pool=asyncio.Semaphore(settings.stats_public_concurrency);_public_pools[loop]=pool
    return pool


async def persist_observation(account_id,post_id,fresh,source,*,lane):
    values=refresh.clean_values(fresh)
    if not values:return False
    async with observation_lock(post_id),SessionMaker() as session:
        post=await session.scalar(select(Post).where(Post.id==post_id,Post.account_id==UUID(str(account_id)),
            Post.status==PostStatus.published).with_for_update())
        if not post:return False
        now=datetime.now(UTC)
        previous=post.stats_json or {}
        snapshot_at=refresh.moment(previous.get('metric_snapshot_at'))
        snapshot=(not snapshot_at or now-snapshot_at>=timedelta(hours=1)
            or any(previous.get(key)!=value for key,value in values.items()))
        if snapshot:record_post_snapshot(session,post,values)
        post.stats_json=refresh.merge(post.stats_json,values)
        if snapshot:post.stats_json={**post.stats_json,'metric_snapshot_at':now.isoformat()}
        post.stats_json={**post.stats_json,'metrics_source':source,
            'metric_sources':{**(post.stats_json or {}).get('metric_sources',{}),**{key:source for key in values}}}
        refresh.set_lane(post,lane,'UPDATED',success=True)
        await session.commit()
    return True


async def claim_attempt(account_id,post_id,lane,*,force=False):
    async with observation_lock(post_id),SessionMaker() as session:
        post=await session.scalar(select(Post).where(Post.id==post_id,Post.account_id==UUID(str(account_id)),
            Post.status==PostStatus.published).with_for_update())
        if not post or not force and not refresh.due(post,lane):return False
        # A second process cannot take over a live collection on the same post.
        state=refresh.lane_state(post,lane);attempt=refresh.moment(state.get('attempted_at'))
        if state.get('status')=='COLLECTING' and attempt and datetime.now(UTC)-attempt<timedelta(minutes=6):return False
        refresh.set_lane(post,lane,'COLLECTING');await session.commit()
        return True


async def finish_attempt(account_id,post_id,lane,reason):
    async with observation_lock(post_id),SessionMaker() as session:
        post=await session.scalar(select(Post).where(Post.id==post_id,Post.account_id==UUID(str(account_id))).with_for_update())
        if post and refresh.lane_state(post,lane).get('status')=='COLLECTING':
            refresh.set_lane(post,lane,'UNAVAILABLE',reason=reason)
            await session.commit()


async def collect_public_posts(account_id,login,posts,*,force=False):
    """Independent bounded network lane; each result is committed immediately."""
    observed={};failures=0
    async def read(post):
        nonlocal failures
        async with public_slots():
            if not await claim_attempt(account_id,post.id,'public',force=force):return
            match=re.search(r'/video/(\d{15,20})(?:$|[/?])',post.post_url or '')
            try:
                fresh=await asyncio.to_thread(tiktok_publisher.public_video_stats,match[1],login) if match and failures<3 else None
                if fresh and await persist_observation(account_id,post.id,fresh,'public_page',lane='public'):
                    observed[post.id]=fresh
                    failures=0
                else:failures+=1
            except Exception:
                failures+=1  # Preserve completed observations; back off this source.
            finally:
                await finish_attempt(account_id,post.id,'public','Публичная страница не отдала показатели')
    await asyncio.gather(*(read(post) for post in posts))
    return observed


@task('stats_public_collection',retry_delays=())
async def collect_public_account_stats(account_id:str):
    if not settings.monitoring_enabled:return
    if not settings.stats_phone_fallback_enabled:
        return await collect_web_account_stats(account_id)
    async with SessionMaker() as session:
        account=await session.get(Account,UUID(account_id))
        if not account or account.platform is not Platform.tiktok or account.publish_via is not PublishVia.vmos or account.external_ref:return
        posts=list(await session.scalars(select(Post).where(Post.account_id==account.id,Post.status==PostStatus.published,
            Post.post_url.is_not(None),Post.actual_time>=datetime.now(UTC)-timedelta(days=settings.stats_window_days))
            .order_by(Post.actual_time.desc())))
        posts=sorted((p for p in posts if refresh.due(p,'public')),key=lambda p:(not refresh.requested(p,'public'),
            -(refresh.moment(p.actual_time) or datetime.min.replace(tzinfo=UTC)).timestamp()))[:settings.stats_max_posts]
        login=account.login
    await collect_public_posts(account_id,login,posts)


async def web_account(session, account):
    """Use the phone's configured proxy, without opening or reserving it."""
    from app.db.onboarding_models import OnboardingDevice, OnboardingProxy
    from app.services.onboarding_geo import proxy_url
    proxy = account.proxy
    timezone = account.timezone
    if account.vmos_pad_code:
        device = await session.scalar(select(OnboardingDevice).where(
            OnboardingDevice.provider_ref == account.vmos_pad_code))
        if device:
            if device.user_id != account.user_id:
                raise ValueError("WEB_METRICS_RESOURCE_OWNER_MISMATCH")
            if device.proxy_id:
                bound = await session.get(OnboardingProxy, device.proxy_id)
                if not bound or bound.user_id != account.user_id:
                    raise ValueError("WEB_METRICS_RESOURCE_OWNER_MISMATCH")
                proxy = await proxy_url(session, bound)
                timezone = bound.timezone or timezone
    return WebAccount(id=str(account.id), login=account.login, password="", proxy=proxy, timezone=timezone)


async def collect_web_account_stats(account_id, *, force=False):
    """Public HTTP then rendered web pages; never silently use a phone."""
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        if (not account or account.external_ref or account.publish_via is not PublishVia.vmos
                or account.platform not in (Platform.tiktok, Platform.instagram)):
            return
        platform = account.platform.value
        rows = list(await session.scalars(select(Post).where(
            Post.account_id == account.id, Post.status == PostStatus.published,
            Post.post_url.is_not(None), Post.actual_time >= datetime.now(UTC)-timedelta(days=settings.stats_window_days)
        ).order_by(Post.actual_time.desc())))
        rows = sorted((p for p in rows if force or refresh.due(p, 'general')),
                      key=lambda p: (not refresh.requested(p, 'general'),
                                     -(refresh.moment(p.actual_time) or datetime.now(UTC)).timestamp()))[:min(6, settings.stats_max_posts)]
        if not rows:
            return
        try:
            reader = await web_account(session, account)
        except Exception:
            # No exception bodies: proxy resolution can contain credentials.
            for post in rows:
                refresh.set_lane(post, 'general', 'COLLECTING')
                refresh.set_lane(post, 'general', 'UNAVAILABLE', reason='Не удалось подготовить веб-доступ через прокси аккаунта')
            await session.commit()
            return
    selected = [p for p in rows if await claim_attempt(account_id, p.id, 'general', force=force)]
    if not selected:
        return
    observed = {}

    async def browser_observation(pid, values):
        if pid in {p.id for p in selected} and await persist_observation(account_id, pid, values, 'web_browser', lane='general'):
            observed[pid] = {**observed.get(pid, {}), **values}

    reason = ('TikTok не отдал публичные показатели. Для сбора через Studio нужен веб-вход'
              if platform == 'tiktok' else 'Веб-страница не отдала показатели. Телефон для сбора не используется')
    try:
        if platform == 'tiktok' and tiktok_studio_metrics.configured(account):
            state = tiktok_studio_metrics.load_session(account)
            items, next_state = await tiktok_studio_metrics.collect(reader, state)
            matched = match_tiktok_items(selected, items)
            async with SessionMaker() as session:
                current = await session.get(Account, UUID(account_id), with_for_update=True)
                if not current or current.login.casefold() != reader.login.casefold():
                    raise tiktok_studio_metrics.StudioSessionError('STUDIO_SESSION_OWNER_MISMATCH')
                if matched:
                    tiktok_studio_metrics.save_session(current, next_state,
                        verified_video_ids=[item['item_id'] for item in matched.values()])
                    await session.commit()
            for pid, item in matched.items():
                await persist_observation(account_id, pid, item, 'tiktok_studio', lane='general')
            reason = 'TikTok Studio пока не вернула показатели этого ролика. Повторная проверка запланирована'
            return
        if platform == 'tiktok':
            async def public(post):
                key = web_metrics.media_key(post.post_url, platform)
                if not key:
                    return
                async with public_slots():
                    try:
                        values = await asyncio.to_thread(tiktok_publisher.public_video_stats, key, reader.login)
                    except Exception:
                        return
                if values and await persist_observation(account_id, post.id, values, 'public_page', lane='general'):
                    observed[post.id] = values
            await asyncio.gather(*(public(p) for p in selected))
        missing = {p.id: p.post_url for p in selected if not all(k in observed.get(p.id, {}) for k in refresh.COUNTERS)}
        if missing:
            await web_metrics.collect(reader, platform, missing, on_observation=browser_observation)
    except tiktok_studio_metrics.StudioSessionError:
        reason = 'Веб-сессия TikTok Studio недействительна. Нужен повторный веб-вход для сбора метрик'
    except PublishError:
        reason = 'TikTok Studio не отдала показатели. Проверьте веб-сессию; вход на телефоне не изменялся'
    except Exception:
        # Access/login/challenge failure is a metrics failure, never an account
        # failure or a reason to take the Android device. Keep saved observations.
        pass
    finally:
        for post in selected:
            await finish_attempt(account_id, post.id, 'general', reason)


async def collect_phone_posts(account_id,posts,platform,*,force=False):
    selected=[];saved=set()
    for post in posts[:3 if platform is Platform.instagram else 6]:
        if await claim_attempt(account_id,post.id,'phone',force=force):selected.append(post)
    if not selected:return {}
    async def observed(pid,fresh):
        if pid not in {p.id for p in selected}:return
        if await persist_observation(account_id,pid,fresh,'phone',lane='phone'):saved.add(pid)
    collector=collect_phone_metrics if platform is Platform.tiktok else collect_instagram_phone_metrics
    try:
        result=await collector(account_id,{p.id:p.post_url for p in selected if p.post_url},on_observation=observed)
        for pid,fresh in result.items():
            if pid not in saved:await observed(pid,fresh)
        if not result:
            # A publication/manual task can reserve the phone after dispatcher
            # precheck. That race is waiting for a resource, not a source failure.
            async with SessionMaker() as session:
                account=await session.get(Account,UUID(account_id))
                busy=await session.scalar(select(VmosTask.id).where(VmosTask.pad_code==account.vmos_pad_code,
                    VmosTask.status.not_in(vmos_tasks.TERMINAL)).limit(1)) if account else None
                upcoming=await session.scalar(select(Post.id).join(Account,Post.account_id==Account.id).where(
                    Account.vmos_pad_code==account.vmos_pad_code,Post.status.in_((PostStatus.scheduled,PostStatus.publishing)),
                    Post.scheduled_time<=datetime.now(UTC)+timedelta(minutes=3)).limit(1)) if account else None
                if busy is not None or upcoming is not None:
                    for selected_post in selected:
                        p=await session.get(Post,selected_post.id,with_for_update=True)
                        if p is None:continue
                        if refresh.lane_state(p,'phone').get('status')!='COLLECTING':continue
                        data=dict(p.stats_json or {});collection=dict(data.get('metrics_collection') or {})
                        collection['phone']={**collection.get('phone',{}),'status':'WAITING',
                            'next_attempt_at':(datetime.now(UTC)+timedelta(seconds=settings.stats_dispatch_seconds)).isoformat()}
                        collection['waiting_reason']='PUBLICATION' if upcoming is not None else 'BUSY'
                        p.stats_json={**data,'metrics_collection':collection}
                    await session.commit()
        return result
    finally:
        for post in selected:
            await finish_attempt(account_id,post.id,'phone','Телефон пока не вернул показатели ролика')


def record_post_snapshot(session, post: Post, fresh: dict) -> None:
    """Record an actual observation; absent metrics are never inferred as zero."""
    observed = {key: value for key in ("views", "likes", "comments", "shares")
                if type(value := fresh.get(key)) is int and value >= 0}
    extra = {key: value for key in ("reach", "engagement_rate", "watch_time",
                                   "completion_rate", "profile_visits", "clicks", "conversions")
             if (value := fresh.get(key)) is not None and type(value) in (int, float)
             and value >= 0}
    if not observed and not extra:
        return
    session.add(PostMetricSnapshot(
        post_id=post.id, observed_at=datetime.now(UTC),
        **observed, extra_json=extra or None,
    ))


async def collect_all_stats() -> None:
    """Dispatch due observations; public reads do not depend on a phone lease."""
    if not settings.monitoring_enabled:return
    async with SessionMaker() as session:
        rows=(await session.execute(select(Post,Account).join(Account,Account.id==Post.account_id).where(
            Post.status==PostStatus.published,Post.actual_time>=datetime.now(UTC)-timedelta(days=settings.stats_window_days),
            or_(Account.status.in_(COLLECTED_STATUSES),and_(Account.platform==Platform.tiktok,Account.status==AccountStatus.paused))
        ))).all()
        eligible={}
        for post,account in rows:
            mobile=account.publish_via is PublishVia.vmos and not account.external_ref
            if mobile and not settings.stats_phone_fallback_enabled:
                if post.post_url and refresh.due(post, 'general'):
                    eligible[str(account.id)] = 'stats_collection'
            elif mobile:
                if account.platform is Platform.tiktok and post.post_url and refresh.due(post,'public'):
                    eligible[str(account.id)]='stats_public_collection'
            elif (post.post_url or account.platform is Platform.tiktok) and refresh.due(post,'general'):
                eligible[str(account.id)]='stats_collection'
    for account_id,handler in eligible.items():
        await enqueue(handler,account_id=account_id,**({'due_only':True} if handler=='stats_collection' else {}))
    await collect_mobile_stats()


async def _mobile_stats_accounts(session, pad_code: str | None = None) -> list[Account]:
    query = select(Account,Post).join(Post, Post.account_id == Account.id).where(
        Account.platform.in_((Platform.tiktok,Platform.instagram)),Account.publish_via==PublishVia.vmos,
        Account.vmos_pad_code.is_not(None),or_(Account.external_ref.is_(None),Account.external_ref==""),
        Account.status.in_(COLLECTED_STATUSES),Post.status==PostStatus.published,Post.post_url.is_not(None),
        Post.actual_time>=datetime.now(UTC)-timedelta(days=settings.stats_window_days))
    if pad_code is not None:query=query.where(Account.vmos_pad_code==pad_code)
    rows=(await session.execute(query)).all()
    return list({a.id:a for a,p in rows if refresh.phone_due(p,a.platform.value)}.values())



async def collect_mobile_stats() -> None:
    """One dispatcher per phone: web latency must not let another account jump ahead."""
    if not settings.monitoring_enabled or not settings.stats_phone_fallback_enabled:
        return
    async with SessionMaker() as session:
        pads = {account.vmos_pad_code for account in await _mobile_stats_accounts(session)}
    for pad_code in sorted(pads):
        await enqueue("mobile_stats_collection", pad_code=pad_code)


@task("mobile_stats_collection",retry_delays=())
async def collect_mobile_device_stats(pad_code: str) -> None:
    """Drain a bounded round of due accounts without a five-minute gap."""
    if not settings.monitoring_enabled or not settings.stats_phone_fallback_enabled:return
    seen=set()
    for _ in range(3):
        async with SessionMaker() as session:
            busy=await session.scalar(select(VmosTask.id).where(VmosTask.pad_code==pad_code,
                VmosTask.status.not_in(vmos_tasks.TERMINAL)).limit(1))
            imminent=await session.scalar(select(Post.id).join(Account,Post.account_id==Account.id).where(
                Account.vmos_pad_code==pad_code,Post.status.in_((PostStatus.scheduled,PostStatus.publishing)),
                or_(Post.status==PostStatus.publishing,Account.status.in_((AccountStatus.active,AccountStatus.warming_up))),
                Post.scheduled_time<=datetime.now(UTC)+timedelta(minutes=3)).limit(1))
            if busy is not None or imminent is not None:
                await mark_phone_waiting(session,pad_code,'PUBLICATION' if imminent is not None else 'BUSY')
                return
            accounts=[a for a in await _mobile_stats_accounts(session,pad_code) if a.id not in seen]
            ids=[a.id for a in accounts]
            attempts=dict((await session.execute(select(VmosTask.account_id,func.max(VmosTask.created_at)).where(
                VmosTask.account_id.in_(ids),VmosTask.operation=='live_control',
                VmosTask.phase.in_(('collecting_metrics','metrics_completed'))).group_by(VmosTask.account_id))).all()) if ids else {}
            selected=None
            for account in sorted(accounts,key=lambda a:(refresh.moment(attempts.get(a.id)) or datetime.min.replace(tzinfo=UTC),str(a.id))):
                if await vmos_tasks.has_current_login(session,account):selected=account.id;break
                await mark_phone_waiting(session,pad_code,'SESSION',account_id=account.id)
        if selected is None:return
        seen.add(selected)
        try:await collect_account_stats(str(selected),phone_only=True)
        except Exception:
            continue  # One failed account must not block the remaining phone round.


async def mark_phone_waiting(session,pad_code,reason,*,account_id=None):
    query=select(Post).join(Account,Post.account_id==Account.id).where(
        Account.vmos_pad_code==pad_code,Post.status==PostStatus.published,
        Post.actual_time>=datetime.now(UTC)-timedelta(days=settings.stats_window_days))
    if account_id:query=query.where(Post.account_id==account_id)
    rows=list(await session.scalars(query))
    for post in rows:
        collection=dict((post.stats_json or {}).get('metrics_collection') or {})
        if collection.get('waiting_reason')==reason:continue
        post.stats_json={**(post.stats_json or {}),'metrics_collection':{**collection,'waiting_reason':reason}}
    await session.commit()


async def _через_postmypost(session, account: Account, posts: list[Post]) -> int:
    """Метрики из аналитики Postmypost. Возвращает, сколько публикаций обновили.

    Сопоставляем по адресу ролика: он у них лежит в `external_url`. Это
    надёжнее сопоставления по времени — их `created_at` берётся у площадки и с
    нашим `actual_time` расходится на минуты.

    Кроме привычных просмотров и лайков здесь приезжают **охват и
    вовлечённость**, которых у нас не было никогда: через браузер площадка их
    не показывает.
    """
    сегодня = datetime.now(UTC).date()
    с = сегодня.fromordinal(сегодня.toordinal() - settings.stats_window_days)
    try:
        записи = await pmp.в_потоке(_снять_аналитику, account.external_ref, с, сегодня)
    except Exception as e:  # noqa: BLE001 — сбор метрик не должен ронять задачу
        await db_log(
            session, "WARNING", MODULE,
            f"Метрики {account.login} из Postmypost не собрались: {e}",
            account_id=account.id,
        )
        return 0

    по_адресу = {
        (з.get("external_url") or "").rstrip("/"): з.get("analytics") or {}
        for з in записи
        if з.get("external_url")
    }
    обновлено = 0
    for post in posts:
        свежие = по_адресу.get((post.post_url or "").rstrip("/"))
        if not свежие:
            continue
        available = {key: int(value) for key in ("views", "likes", "comments", "shares", "reach")
                     if (value := свежие.get(key)) is not None and type(value) in (int, float) and value >= 0}
        if (rate := свежие.get("engagement_rate_reach")) is not None:
            available["engagement_rate"] = float(rate)
        if not available:
            continue
        record_post_snapshot(session, post, available)
        post.stats_json = refresh.merge(post.stats_json,available)
        refresh.set_lane(post,'general','UPDATED',success=True)
        обновлено += 1

    await db_log(
        session, "INFO", MODULE,
        f"Метрики {account.login} из Postmypost: обновлено {обновлено} из {len(posts)}",
        account_id=account.id,
    )
    return обновлено


def _снять_аналитику(external_ref: str, с, по) -> list[dict]:
    with pmp.Клиент(таймаут=120.0) as клиент:
        return клиент.аналитика_публикаций(external_ref, с, по)


def match_tiktok_items(posts: list[Post], items: list[dict]) -> dict[int, dict]:
    """Привязать ролики Studio к публикациям по ID или однозначному времени.

    Старые браузерные публикации не хранят TikTok ID. Для них принимаем
    совпадение по времени только тогда, когда оно единственное с обеих сторон.
    После первого сбора ID сохраняется и дальнейшие чтения точные.
    """
    by_id = {item["item_id"]: item for item in items}
    matched: dict[int, dict] = {}
    reserved: set[str] = set()
    for post in posts:
        url_id = web_metrics.media_key(post.post_url, 'tiktok')
        reference = post.external_ref or ''
        external_id = reference if reference.isdigit() else None
        # VMOS transport refs identify a phone task, never a TikTok video.
        # Contradictory media IDs need inspection instead of a guessed match.
        if url_id and external_id and url_id != external_id:
            continue
        item_id = url_id or external_id
        if item_id in by_id and item_id not in reserved:
            matched[post.id] = by_id[item_id]
            reserved.add(item_id)

    candidates: dict[int, list[dict]] = {}
    for post in posts:
        if post.id in matched or post.actual_time is None:
            continue
        if post.external_ref or post.post_url:
            continue
        posted_at = post.actual_time
        if posted_at.tzinfo is None:
            posted_at = posted_at.replace(tzinfo=UTC)
        candidates[post.id] = [
            item for item in items
            if item["item_id"] not in reserved
            and abs(posted_at.timestamp() - item["post_time"]) <= TIKTOK_MATCH_TOLERANCE_SECONDS
        ]

    for post_id, options in candidates.items():
        if len(options) != 1:
            continue
        item = options[0]
        if sum(item in other for other in candidates.values()) == 1:
            matched[post_id] = item
    return matched


async def _через_tiktok_studio(account_id: str, creds, post_ids: list[int], login: str) -> None:
    try:
        items, session_state = await tiktok_publisher.collect_studio_stats(creds)
    except PublishError as error:
        async with SessionMaker() as session:
            await db_log(
                session, "WARNING", MODULE,
                f"Метрики TikTok {login} не собрались: {error.message}",
                account_id=UUID(account_id),
            )
            await session.commit()
        return

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        if account is not None and годная_сессия(session_state):
            account.session_data = session_state
        posts = list(await session.scalars(select(Post).where(Post.id.in_(post_ids))))
        matched = match_tiktok_items(posts, items)
        updated = 0
        for post in posts:
            item = matched.get(post.id)
            if item is None:
                continue
            fresh = {key: item[key] for key in ("views", "likes", "comments", "shares")}
            merged = merge_stats(post.stats_json, fresh)
            if merged != post.stats_json or post.external_ref != item["item_id"]:
                record_post_snapshot(session, post, fresh)
                post.stats_json = merged
                refresh.set_lane(post,'general','UPDATED',success=True)
                post.external_ref = item["item_id"]
                updated += 1
        await db_log(
            session, "INFO", MODULE,
            f"Метрики TikTok {login} из Studio: привязано {len(matched)} из {len(posts)}, обновлено {updated}",
            account_id=UUID(account_id),
        )
        await session.commit()


@task("stats_collection",retry_delays=())
async def collect_account_stats(account_id: str, *, phone_only: bool = False, due_only: bool = False):
    if not settings.stats_phone_fallback_enabled:
        async with SessionMaker() as session:
            account = await session.get(Account, UUID(account_id))
            web_mobile = bool(account and account.publish_via is PublishVia.vmos and not account.external_ref
                              and account.platform in (Platform.tiktok, Platform.instagram))
        if web_mobile:
            if not phone_only:
                await collect_web_account_stats(account_id, force=not due_only)
            return
    started=datetime.now(UTC)
    try:
        await _collect_account_stats(account_id,phone_only=phone_only,due_only=due_only)
    finally:
        async with SessionMaker() as session:
            posts=list(await session.scalars(select(Post).where(Post.account_id==UUID(account_id),Post.status==PostStatus.published,
                Post.actual_time>=datetime.now(UTC)-timedelta(days=settings.stats_window_days))))
            for post in posts:
                state=refresh.lane_state(post,'general');attempt=refresh.moment(state.get('attempted_at'))
                if state.get('status')=='COLLECTING' and attempt and attempt>=started:
                    refresh.set_lane(post,'general','UNAVAILABLE',reason='Источник пока не вернул новые показатели')
            await session.commit()


async def _collect_account_stats(account_id: str, *, phone_only: bool = False, due_only: bool = False) -> None:
    since = datetime.now(UTC) - timedelta(days=settings.stats_window_days)

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        if account is None:
            return
        phone_tiktok = (account.platform is Platform.tiktok
                        and account.publish_via is PublishVia.vmos
                        and not account.external_ref)
        phone_instagram = (account.platform is Platform.instagram
                           and account.publish_via is PublishVia.vmos
                           and bool(account.vmos_pad_code) and not account.external_ref)
        browser_tiktok = (account.platform is Platform.tiktok
                          and account.publish_via is not PublishVia.vmos
                          and not account.external_ref)
        conditions = [
            Post.account_id == account.id,
            Post.status == PostStatus.published,
            Post.actual_time >= since,
        ]
        if not browser_tiktok:
            conditions.append(Post.post_url.is_not(None))
        posts = list(
            await session.scalars(
                select(Post)
                .where(*conditions)
                .order_by(Post.actual_time.desc())
            )
        )
        if phone_only:
            posts=[p for p in posts if refresh.phone_due(p,account.platform.value)]
        elif due_only:
            posts=[p for p in posts if refresh.due(p,'general')]
        posts=sorted(posts,key=lambda p:(not refresh.requested(p,'phone' if phone_only else 'general'),
            -(refresh.moment(p.actual_time) or datetime.now(UTC)).timestamp()))[:settings.stats_max_posts]
        if not posts:
            return

        # Подключённый к Postmypost аккаунт меряем его аналитикой: там есть
        # охват и вовлечённость. Браузерные аккаунты читаем с самой площадки.
        if not (phone_tiktok or phone_instagram):
            from app.services import browser_priority
            due_publication=await session.scalar(select(Post.id).where(Post.account_id==account.id,
                Post.status.in_((PostStatus.scheduled,PostStatus.publishing)),
                Post.scheduled_time<=datetime.now(UTC)+timedelta(minutes=3)).limit(1))
            if browser_priority.posting_requested() or due_publication:
                for post in posts:
                    collection=dict((post.stats_json or {}).get('metrics_collection') or {})
                    post.stats_json={**(post.stats_json or {}),'metrics_collection':{**collection,'waiting_reason':'PUBLICATION'}}
                await session.commit();return
            for post in posts:refresh.set_lane(post,'general','COLLECTING')
            await session.commit()
        if account.external_ref:
            await _через_postmypost(session, account, posts)
            await session.commit()
            return

        if phone_tiktok or phone_instagram:
            login = account.login
        elif browser_tiktok:
            creds = credentials(account)
            post_ids = [post.id for post in posts]
            login = account.login
            # Браузер запускаем после закрытия DB-сессии ниже.
        elif account.platform is not Platform.instagram:
            название = getattr(account.platform, "value", account.platform)
            await db_log(
                session, "INFO", MODULE,
                f"Метрики {account.login} не собираем: чтения для {название} ещё нет",
                account_id=account.id,
            )
            await session.commit()
            return
        else:
            creds = credentials(account)
            urls = [post.post_url for post in posts if post.post_url]
            login = account.login

    if phone_tiktok:
        if not phone_only:
            await collect_public_posts(account_id,login,posts,force=True)
            async with SessionMaker() as session:
                posts=list(await session.scalars(select(Post).where(Post.id.in_([p.id for p in posts]))))
        missing=[p for p in posts if refresh.phone_due(p,'tiktok')]
        await collect_phone_posts(account_id,missing,Platform.tiktok)
        return

    if phone_instagram:
        await collect_phone_posts(account_id,posts,Platform.instagram,force=not phone_only)
        return

    if browser_tiktok:
        await _через_tiktok_studio(account_id, creds, post_ids, login)
        return

    try:
        collected, session_state = await collect_stats(creds, urls)
    except PublishError as error:
        # Статус аккаунта здесь не трогаем: этим занимается проверка из
        # monitoring.py, а сбор метрик — дело второстепенное.
        async with SessionMaker() as session:
            await db_log(
                session, "WARNING", MODULE,
                f"Метрики аккаунта {login} не собрались: {error.message}",
                account_id=UUID(account_id),
            )
            await session.commit()
        return

    updated = 0
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        if account is not None:
            # Только годный снимок — см. `годная_сессия`.
            if годная_сессия(session_state):
                account.session_data = session_state

        for post in await session.scalars(
            select(Post).where(Post.account_id == UUID(account_id), Post.post_url.in_(urls))
        ):
            fresh = collected.get(post.post_url or "")
            if not fresh:
                continue
            merged = merge_stats(post.stats_json, fresh)
            if merged != post.stats_json:
                record_post_snapshot(session, post, fresh)
                post.stats_json = merged
                refresh.set_lane(post,'general','UPDATED',success=True)
                updated += 1

        await db_log(
            session, "INFO", MODULE,
            f"Метрики аккаунта {login}: обновлено публикаций {updated} из {len(urls)}",
            account_id=UUID(account_id),
        )
        await session.commit()


def merge_stats(current: dict | None, fresh: dict) -> dict:
    """Слить новые цифры со старыми.

    None в свежих данных означает «не нашли на странице» — такое значение
    пропускаем, иначе смена вёрстки обнулила бы уже собранную статистику.
    """
    return refresh.merge(current,fresh)
