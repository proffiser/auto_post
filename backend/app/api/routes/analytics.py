"""Аналитика (ТЗ 1.3 — базовая на MVP).

Цифры берутся из `posts.stats_json`; наполняет его сборщик статистики из
Фазы 3-4, поэтому до появления реальных публикаций все метрики нулевые —
это ожидаемо, а не поломка.
"""

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import APIRouter, Query
from sqlalchemy import func, select

from app.api.deps import CurrentUser, SessionDep
from app.core.errors import Invalid
from app.db.models import Account, AccountStatus, Post, PostStatus, Video
from app.schemas.misc import (
    ActivityBreakdown,
    AnalyticsSummary,
    Metric,
    OverviewStats,
    SeriesPoint,
    TopAccount,
)

router = APIRouter(prefix="/analytics", tags=["analytics"])

_INACTIVE = (AccountStatus.paused, AccountStatus.warming_up)
_ERROR = (AccountStatus.banned, AccountStatus.shadow_banned)


def _delta_pct(current: int, previous: int) -> float:
    """Прирост в процентах. Без базы сравнения (0 → что-то) показываем 100%."""
    if previous == 0:
        return 100.0 if current else 0.0
    return round((current - previous) / previous * 100, 1)


def _moment(post: Post) -> datetime:
    moment = post.actual_time or post.scheduled_time
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _stat(post: Post, field: str) -> int:
    return int((post.stats_json or {}).get(field, 0) or 0)


async def _published(
    session: SessionDep, user_id: UUID, since: datetime, account_id: UUID | None = None
) -> list[Post]:
    query = (
        select(Post)
        .join(Account, Account.id == Post.account_id)
        .where(Account.user_id == user_id, Post.status == PostStatus.published)
    )
    if account_id:
        query = query.where(Post.account_id == account_id)
    posts = list(await session.scalars(query))
    return [p for p in posts if _moment(p) >= since]


@router.get("/overview", response_model=OverviewStats)
async def overview(
    user: CurrentUser, session: SessionDep, days: int = Query(7, ge=1, le=365)
) -> OverviewStats:
    now = datetime.now(UTC)
    period_start = now - timedelta(days=days)
    previous_start = now - timedelta(days=days * 2)

    statuses = list(
        await session.scalars(select(Account.status).where(Account.user_id == user.id))
    )
    projects_total = (
        await session.scalar(
            select(func.count()).select_from(Video).where(Video.user_id == user.id)
        )
        or 0
    )

    posts = await _published(session, user.id, previous_start)
    current = [p for p in posts if _moment(p) >= period_start]
    previous = [p for p in posts if _moment(p) < period_start]

    views_now = sum(_stat(p, "views") for p in current)
    views_before = sum(_stat(p, "views") for p in previous)

    return OverviewStats(
        accounts_active=sum(1 for s in statuses if s is AccountStatus.active),
        projects_total=projects_total,
        posts_in_period=len(current),
        views_in_period=views_now,
        views_delta_pct=_delta_pct(views_now, views_before),
        activity=ActivityBreakdown(
            active=sum(1 for s in statuses if s is AccountStatus.active),
            inactive=sum(1 for s in statuses if s in _INACTIVE),
            error=sum(1 for s in statuses if s in _ERROR),
        ),
    )


@router.get("/summary", response_model=AnalyticsSummary)
async def summary(
    user: CurrentUser,
    session: SessionDep,
    days: int = Query(7, ge=1, le=365),
    account: str = "all",
) -> AnalyticsSummary:
    now = datetime.now(UTC)
    period_start = now - timedelta(days=days)
    previous_start = now - timedelta(days=days * 2)

    account_id: UUID | None = None
    if account and account != "all":
        try:
            account_id = UUID(account)
        except ValueError as e:
            raise Invalid("account должен быть UUID или all", "INVALID_ACCOUNT_ID") from e

    posts = await _published(session, user.id, previous_start, account_id)
    current = [p for p in posts if _moment(p) >= period_start]
    previous = [p for p in posts if _moment(p) < period_start]

    def metric(field: str) -> Metric:
        value = sum(_stat(p, field) for p in current)
        return Metric(value=value, delta_pct=_delta_pct(value, sum(_stat(p, field) for p in previous)))

    followers_query = select(Account.followers).where(Account.user_id == user.id)
    if account_id:
        followers_query = followers_query.where(Account.id == account_id)
    followers = sum(await session.scalars(followers_query))

    per_day: dict[str, int] = defaultdict(int)
    for post in current:
        per_day[_moment(post).date().isoformat()] += _stat(post, "views")

    series = [
        SeriesPoint(
            date=datetime.combine(
                (now - timedelta(days=days - 1 - offset)).date(),
                datetime.min.time(),
                tzinfo=UTC,
            ),
            views=per_day.get((now - timedelta(days=days - 1 - offset)).date().isoformat(), 0),
        )
        for offset in range(days)
    ]

    by_account: dict[UUID, int] = defaultdict(int)
    for post in current:
        by_account[post.account_id] += _stat(post, "views")
    top = sorted(by_account.items(), key=lambda kv: kv[1], reverse=True)[:5]

    return AnalyticsSummary(
        views=metric("views"),
        likes=metric("likes"),
        comments=metric("comments"),
        # Историю подписчиков не храним — прирост появится вместе с Фазой 4.
        followers=Metric(value=followers, delta_pct=0.0),
        series=series,
        top_accounts=[TopAccount(account_id=str(a), views=v) for a, v in top],
    )
