"""Публикации (ТЗ 1.3 /posts/*)."""

import asyncio
from datetime import UTC, datetime, timedelta
import re
from uuid import UUID
from typing import Literal

from fastapi import APIRouter, Query, Response, status
from pydantic import BaseModel,Field
from sqlalchemy import func, or_, select

from app.api.deps import CurrentUser, SessionDep
from app.core.errors import Conflict, Invalid, NotFound
from app.core.config import settings
from app.db.models import Account, Platform, Post, PostStatus, PublishVia, Video, VideoStatus, VmosTask
from app.schemas.common import Paginated
from app.schemas.posts import BulkScheduleIn, PlanIn, PostOut, PostPatch, ScheduleIn
from app.services import schedule_planner, templating
from app.services.studio_publishing import require_duration
from app.services.tiktok_publisher import public_video_detail

router = APIRouter(prefix="/posts", tags=["posts"])


class MetricsRefreshInput(BaseModel):
    post_ids:list[int]=Field(default_factory=list,max_length=100)
    account_id:UUID|None=None


@router.post('/metrics/refresh',status_code=202)
async def refresh_post_metrics(payload:MetricsRefreshInput,user:CurrentUser,session:SessionDep):
    from app.services import stats,metric_refresh
    if not settings.monitoring_enabled:raise Invalid('Сбор статистики выключен на сервере','METRICS_DISABLED')
    if len(payload.post_ids)>100 or len(set(payload.post_ids))!=len(payload.post_ids):
        raise Invalid('Выберите не больше 100 разных публикаций','INVALID_METRICS_SELECTION')
    query=select(Post).join(Account,Post.account_id==Account.id).where(Account.user_id==user.id)
    if payload.post_ids:query=query.where(Post.id.in_(payload.post_ids))
    else:query=query.where(Post.status==PostStatus.published,
        Post.actual_time>=datetime.now(UTC)-timedelta(days=settings.stats_window_days))
    if payload.account_id:query=query.where(Post.account_id==payload.account_id)
    rows=list(await session.scalars(query.order_by(Post.actual_time.desc()).limit(100).with_for_update()))
    if payload.post_ids and len(rows)!=len(payload.post_ids):raise NotFound('Одна из публикаций недоступна')
    now=datetime.now(UTC);requested=0;skipped=0
    for post in rows:
        account=await session.get(Account,post.account_id)
        if post.status is not PostStatus.published:raise Invalid('Статистика доступна после публикации','POST_NOT_PUBLISHED')
        if not post.actual_time or metric_refresh.moment(post.actual_time)<now-timedelta(days=settings.stats_window_days):
            raise Invalid('Эта публикация находится за пределами окна сбора статистики','METRICS_WINDOW_EXPIRED')
        if not post.post_url and (account.platform is not Platform.tiktok or account.publish_via is PublishVia.vmos):
            skipped+=1;continue
        if account.status not in stats.COLLECTED_STATUSES and not (account.platform is Platform.tiktok and account.status.value=='paused'):
            skipped+=1;continue
        data=dict(post.stats_json or {});collection=dict(data.get('metrics_collection') or {})
        last=metric_refresh.moment(collection.get('requested_at'))
        if last and now-last<timedelta(seconds=60):skipped+=1;continue
        collection.update(requested_at=now.isoformat());collection.pop('waiting_reason',None)
        post.stats_json={**data,'metrics_collection':collection};requested+=1
    await session.commit()
    # Durable intent is in Post JSON. API processes never run a phone/browser;
    # the existing worker dispatcher picks it up on its next short tick.
    if settings.runs_background_work:
        await stats.collect_all_stats()
    return {'requested':requested,'skipped':skipped,'status':'QUEUED','pollAfterSeconds':15}


def _require_enabled_publisher(accounts: list[Account]) -> None:
    if settings.vmos_only_publishing and any(
        account.platform not in {Platform.tiktok, Platform.instagram}
        or account.publish_via is not PublishVia.vmos
        or not account.vmos_pad_code
        for account in accounts
    ):
        raise Invalid(
            "Публикация доступна для TikTok и Instagram аккаунтов с телефоном VMOS. Привяжите телефон в настройках аккаунта.",
            "VMOS_ONLY_PUBLISHING",
        )


def _caption_for_account(video: Video, override: str | None, account: Account,
                         *, batch_hashtags: list[str] | None = None) -> str:
    caption = templating.compose_caption(
        video, override, account, batch_hashtags=batch_hashtags,
    )
    if (account.platform is Platform.tiktok
            and account.publish_via is PublishVia.vmos
            and templating.hashtag_count(caption) > templating.TIKTOK_APP_HASHTAG_LIMIT):
        raise Invalid(
            "TikTok на телефоне принимает не более 5 хэштегов. Уберите лишние теги из подписи.",
            "TIKTOK_HASHTAG_LIMIT",
        )
    return caption


class MobileConfirmation(BaseModel):
    post_url: str
    confirmation_method: Literal["PUBLIC_PAGE", "RECORDED_PHONE_REVIEW"] = "PUBLIC_PAGE"


@router.post("/{post_id}/confirm-mobile", response_model=PostOut)
async def confirm_mobile_post(post_id: int, payload: MobileConfirmation,
                              user: CurrentUser, session: SessionDep) -> PostOut:
    post = await _get_own_post(session, user.id, post_id)
    account = await session.get(Account, post.account_id)
    if account is None or not (post.external_ref or "").startswith("vmos:") or post.status not in {PostStatus.pending_review, PostStatus.failed}:
        raise Invalid("Эта публикация не ожидает подтверждения VMOS", "NOT_MOBILE_PENDING")
    if account.platform is Platform.instagram:
        reel = re.fullmatch(
            r"https://(?:www\.)?instagram\.com/reel/([A-Za-z0-9_-]{5,30})/?(?:\?[^#]*)?",
            payload.post_url.strip(), re.I,
        )
        if reel is None:
            raise Invalid("Укажите ссылку Instagram вида instagram.com/reel/...", "INVALID_POST_URL")
        canonical = f"https://www.instagram.com/reel/{reel.group(1)}/"
        occupied = await session.scalar(select(Post.id).where(
            Post.post_url == canonical, Post.id != post.id,
        ))
        if occupied is not None:
            raise Invalid("Эта ссылка уже привязана к другой публикации", "POST_URL_IN_USE")
        # The operator explicitly confirms the Instagram post in the app.
        # No public-page verification is implied by this manual action.
        mobile = await session.scalar(select(VmosTask).where(VmosTask.post_id == post.id))
        if mobile is not None:
            mobile.status = "success"
            mobile.phase = "manual_url_confirmed"
            mobile.error_code = mobile.error_message = None
            mobile.result_json = {**(mobile.result_json or {}),
                                  "post_url": canonical,
                                  "confirmation_source": "operator"}
            mobile.finished_at = datetime.now(UTC)
        post.post_url = canonical
        post.status = PostStatus.published
        post.error_message = None
        await session.commit()
        return PostOut.of(post)
    if payload.confirmation_method == "RECORDED_PHONE_REVIEW":
        from app.services.vmos_publication_review import confirm_recorded_phone_review
        await confirm_recorded_phone_review(session, post, account, payload.post_url.strip())
        await session.commit()
        return PostOut.of(post)
    match = re.fullmatch(r"https://(?:www\.)?tiktok\.com/@([^/]+)/video/(\d+)/?", payload.post_url.strip())
    if not match or match.group(1).lower() != account.login.lower():
        raise Invalid("Укажите ссылку на ролик этого TikTok-аккаунта", "INVALID_POST_URL")
    detail = await asyncio.to_thread(public_video_detail, match.group(2), account.login)
    if detail is None:
        raise Invalid("Публичный ролик не найден или автор не совпадает", "POST_NOT_PUBLIC")
    canonical, public_caption, _ = detail
    if post.caption and re.sub(r"\s+", " ", public_caption).strip() != re.sub(
        r"\s+", " ", post.caption
    ).strip():
        raise Invalid("Ссылка ведёт на другой ролик этого аккаунта", "POST_CAPTION_MISMATCH")
    post.post_url = canonical
    post.status = PostStatus.published
    post.error_message = None
    await session.commit()
    return PostOut.of(post)


def _as_utc(moment: datetime) -> datetime:
    """Наивное время считаем UTC — фронтенд шлёт ISO с Z, но Postman может и без."""
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


async def _get_own_post(session: SessionDep, user_id: UUID, post_id: int) -> Post:
    post = await session.scalar(
        select(Post)
        .join(Account, Account.id == Post.account_id)
        .where(Post.id == post_id, Account.user_id == user_id)
    )
    if post is None:
        raise NotFound("Публикация не найдена")
    return post


async def _own_project(session: SessionDep, user_id: UUID, project_id: str) -> Video:
    try:
        # Сериализуем постановку в расписание с очисткой файла после публикации.
        video = await session.scalar(select(Video).where(Video.id == int(project_id)).with_for_update())
    except ValueError as e:
        raise Invalid("projectId должен быть числом", "INVALID_PROJECT_ID") from e
    if video is None or video.user_id != user_id:
        raise NotFound("Проект не найден")
    if video.status is VideoStatus.error:
        raise Conflict("Проект не смонтирован — исправьте ошибку монтажа", "PROJECT_ERROR")
    if video.status is VideoStatus.archived:
        raise Conflict("Файл удалён после публикации. Загрузите видео снова.", "VIDEO_ARCHIVED")
    require_duration(video)
    from app.services.auto_creatives import require_flow_approval
    await require_flow_approval(session, video)
    return video


@router.get("", response_model=Paginated[PostOut])
async def list_posts(
    user: CurrentUser,
    session: SessionDep,
    search: str = "",
    account_id: str = "all",
    status_filter: str = Query("all", alias="status"),
    date_from: datetime | None = Query(None, alias="from"),
    date_to: datetime | None = Query(None, alias="to"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
    sort_by: Literal["scheduled", "published"] = "scheduled",
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=500),
) -> Paginated[PostOut]:
    query = (
        select(Post)
        .join(Account, Account.id == Post.account_id)
        .where(Account.user_id == user.id)
    )

    if account_id and account_id != "all":
        try:
            query = query.where(Post.account_id == UUID(account_id))
        except ValueError as e:
            raise Invalid("accountId должен быть UUID", "INVALID_ACCOUNT_ID") from e
    if status_filter and status_filter != "all":
        query = query.where(Post.status == status_filter)
    if date_from:
        query = query.where(Post.scheduled_time >= _as_utc(date_from))
    if date_to:
        query = query.where(Post.scheduled_time < _as_utc(date_to))
    if search.strip():
        pattern = f"%{search.strip().lower()}%"
        query = query.join(Video, Video.id == Post.video_id).where(
            or_(
                func.lower(Post.caption).like(pattern),
                func.lower(Video.name).like(pattern),
                func.lower(Account.login).like(pattern),
            )
        )

    total = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
    moment = func.coalesce(Post.actual_time, Post.scheduled_time) if sort_by == "published" else Post.scheduled_time
    ordering = moment.asc() if order == "asc" else moment.desc()
    rows = await session.scalars(
        query.order_by(ordering, Post.id.asc() if order == "asc" else Post.id.desc()).offset((page - 1) * per_page).limit(per_page)
    )

    return Paginated[PostOut](
        items=[PostOut.of(p) for p in rows], total=total, page=page, per_page=per_page
    )


@router.post("/schedule", response_model=PostOut, status_code=status.HTTP_201_CREATED)
async def schedule_post(
    payload: ScheduleIn, user: CurrentUser, session: SessionDep
) -> PostOut:
    video = await _own_project(session, user.id, payload.project_id)
    account = await session.scalar(
        select(Account).where(
            Account.id == UUID(payload.account_id), Account.user_id == user.id
        )
    )
    if account is None:
        raise NotFound("Аккаунт не найден")
    _require_enabled_publisher([account])
    from app.services.auto_creatives import require_flow_approval
    await require_flow_approval(session,video,[account.id])

    post = Post(
        account_id=account.id,
        video_id=video.id,
        platform=account.platform,
        caption=_caption_for_account(video, payload.caption, account),
        scheduled_time=_as_utc(payload.scheduled_time),
        status=PostStatus.scheduled,
    )
    session.add(post)
    await session.commit()
    return PostOut.of(post)


@router.post("/schedule/bulk", response_model=list[PostOut], status_code=status.HTTP_201_CREATED)
async def schedule_bulk(
    payload: BulkScheduleIn, user: CurrentUser, session: SessionDep
) -> list[PostOut]:
    """Один проект уходит на несколько аккаунтов со сдвигом по времени."""
    video = await _own_project(session, user.id, payload.project_id)

    try:
        ids = [UUID(a) for a in payload.account_ids]
    except ValueError as e:
        raise Invalid("accountIds должны быть UUID", "INVALID_ACCOUNT_ID") from e

    accounts = {
        a.id: a
        for a in await session.scalars(
            select(Account).where(Account.id.in_(ids), Account.user_id == user.id)
        )
    }
    missing = [str(i) for i in ids if i not in accounts]
    if missing:
        raise NotFound(f"Аккаунты не найдены: {', '.join(missing)}")
    _require_enabled_publisher(list(accounts.values()))
    from app.services.auto_creatives import require_flow_approval
    await require_flow_approval(session,video,ids)

    start = _as_utc(payload.start_at)
    created: list[Post] = []
    for index, account_id in enumerate(ids):
        post = Post(
            account_id=account_id,
            video_id=video.id,
            platform=accounts[account_id].platform,
            # Подпись считаем на каждый аккаунт отдельно: {{account_name}} у
            # каждого свой, одной строкой на всех тут не обойтись.
            caption=_caption_for_account(video, payload.caption, accounts[account_id]),
            scheduled_time=start + timedelta(minutes=payload.interval_minutes * index),
            status=PostStatus.scheduled,
        )
        session.add(post)
        created.append(post)

    await session.commit()
    return [PostOut.of(p) for p in created]


@router.post("/schedule/plan")
async def plan_schedule(
    payload: PlanIn, user: CurrentUser, session: SessionDep
) -> dict:
    """Разложить пачку роликов по времени.

    По умолчанию только считает и возвращает календарь — публикации не
    создаются, пока не придёт `dryRun=false`. Так пользователь сначала видит,
    что получится, и только потом соглашается.
    """
    # Один аккаунт или список — на входе принимаем оба вида, дальше работаем
    # только со списком: одиночный случай это список из одного.
    запрошены = list(payload.account_ids) or ([payload.account_id] if payload.account_id else [])
    if not запрошены:
        raise Invalid("Не выбран ни один аккаунт", "NO_ACCOUNTS")
    try:
        ключи = [UUID(a) for a in запрошены]
    except ValueError as e:
        raise Invalid("accountId должен быть UUID", "INVALID_ACCOUNT_ID") from e

    найдены = {
        a.id: a
        for a in await session.scalars(
            select(Account).where(Account.id.in_(ключи), Account.user_id == user.id)
        )
    }
    # Порядок сохраняем пользовательский: от него зависит, кому какие ролики
    # достанутся при раздаче, и переставлять его молча нельзя.
    accounts = [найдены[k] for k in ключи if k in найдены]
    if len(accounts) != len(ключи):
        raise NotFound("Аккаунт не найден")
    _require_enabled_publisher(accounts)

    # Ролики проверяем разом: чужой или несмонтированный в пачке — повод
    # отказать до расчёта, а не на середине создания публикаций.
    ролики = {
        v.id: v
        for v in await session.scalars(
            select(Video).where(Video.id.in_(payload.video_ids), Video.user_id == user.id).with_for_update()
        )
    }
    пропали = [i for i in payload.video_ids if i not in ролики]
    if пропали:
        raise NotFound(f"Ролики не найдены: {', '.join(map(str, пропали))}")
    не_готовы = [i for i in payload.video_ids if ролики[i].status is not VideoStatus.ready]
    if не_готовы:
        raise Invalid(
            f"Ещё не смонтированы: {', '.join(map(str, не_готовы))}", "VIDEO_NOT_READY"
        )
    for video_id in payload.video_ids:
        require_duration(ролики[video_id])
        from app.services.auto_creatives import require_flow_approval
        await require_flow_approval(session, ролики[video_id], ключи)

    try:
        правило = schedule_planner.Правило(
            mode=payload.mode,
            every_hours=payload.every_hours,
            per_day=payload.per_day,
            span_days=payload.span_days,
            slots=schedule_planner.разобрать_слоты(",".join(payload.slots)),
            weekdays=payload.weekdays,
            randomize_minutes=payload.randomize_minutes,
            avoid_existing=payload.avoid_existing,
            existing_gap_minutes=payload.existing_gap_minutes,
        )
        план = await schedule_planner.построить_много(
            session,
            accounts=accounts,
            video_ids=list(payload.video_ids),
            start_at=payload.start_at,
            правило=правило,
            режим=payload.distribution,
            пропускать_неактивные=payload.skip_inactive_accounts,
        )
    except schedule_planner.ScheduleError as e:
        raise Invalid(str(e), "INVALID_SCHEDULE") from e

    итог = план.as_dict()
    for item in итог["items"]:
        item["caption"] = _caption_for_account(
            ролики[item["videoId"]], payload.caption, найдены[UUID(item["accountId"])],
            batch_hashtags=payload.hashtags,
        )
    if payload.dry_run:
        итог["dryRun"] = True
        итог["batchId"] = None
        return итог

    пачка, посты = await schedule_planner.применить_много(
        session,
        пачка_план=план,
        # Подпись собирается на каждый аккаунт свою: в шаблоне бывает имя
        # аккаунта, и одна подпись на всех подставила бы чужое.
        caption_for=lambda video, account: _caption_for_account(
            video, payload.caption, account, batch_hashtags=payload.hashtags
        ),
    )
    итог["dryRun"] = False
    итог["batchId"] = str(пачка)
    итог["created"] = len(посты)
    return итог


batch_router = APIRouter(prefix="/schedule", tags=["posts"])
batch_router.add_api_route("/batch", plan_schedule, methods=["POST"])


@router.delete("/batch/{batch_id}")
async def cancel_batch(batch_id: str, user: CurrentUser, session: SessionDep) -> dict:
    """Снять с расписания остаток пачки. Опубликованное не трогаем."""
    try:
        ид = UUID(batch_id)
    except ValueError as e:
        raise Invalid("batchId должен быть UUID", "INVALID_BATCH_ID") from e
    снято = await schedule_planner.отменить_пачку(session, ид, user.id)
    return {"batchId": batch_id, "cancelled": снято}


@router.patch("/{post_id}", response_model=PostOut)
async def update_post(
    post_id: int, payload: PostPatch, user: CurrentUser, session: SessionDep
) -> PostOut:
    post = await _get_own_post(session, user.id, post_id)

    if payload.scheduled_time is not None:
        if post.status is not PostStatus.scheduled:
            raise Conflict(
                "Перенести можно только запланированную публикацию", "NOT_SCHEDULED"
            )
        post.scheduled_time = _as_utc(payload.scheduled_time)
    if payload.caption is not None:
        account = await session.get(Account, post.account_id)
        if (account and account.platform is Platform.tiktok
                and account.publish_via is PublishVia.vmos
                and templating.hashtag_count(payload.caption) > templating.TIKTOK_APP_HASHTAG_LIMIT):
            raise Invalid(
                "TikTok на телефоне принимает не более 5 хэштегов. Уберите лишние теги из подписи.",
                "TIKTOK_HASHTAG_LIMIT",
            )
        post.caption = payload.caption

    await session.commit()
    return PostOut.of(post)


@router.delete("/{post_id}", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_post(post_id: int, user: CurrentUser, session: SessionDep) -> Response:
    """Отмена публикации.

    Строку не удаляем: в ТЗ у публикации есть статус `cancelled`, а история
    того, что было запланировано, нужна в статистике.
    """
    post = await _get_own_post(session, user.id, post_id)
    if post.status is PostStatus.published:
        raise Conflict("Опубликованное отменить нельзя", "ALREADY_PUBLISHED")
    post.status = PostStatus.cancelled
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{post_id}/retry", response_model=PostOut)
async def retry_post(post_id: int, user: CurrentUser, session: SessionDep) -> PostOut:
    post = await _get_own_post(session, user.id, post_id)
    account = await session.get(Account, post.account_id)
    if account is not None:
        _require_enabled_publisher([account])
    if (post.external_ref or "").startswith("vmos:") or (account and account.publish_via is PublishVia.vmos):
        raise Conflict(
            "Проверьте публикацию на телефоне и в TikTok перед созданием новой попытки",
            "MOBILE_RETRY_REQUIRES_REVIEW",
        )
    if post.status not in (PostStatus.failed, PostStatus.cancelled):
        raise Conflict("Повторять можно упавшую или отменённую публикацию", "NOT_FAILED")

    post.status = PostStatus.scheduled
    post.error_message = None
    post.scheduled_time = datetime.now(UTC) + timedelta(minutes=5)
    await session.commit()
    return PostOut.of(post)
