"""Схемы уведомлений и аналитики."""

from datetime import datetime

from app.db.models import Notification, NotificationKind
from app.schemas.common import CamelModel


class NotificationOut(CamelModel):
    id: str
    kind: NotificationKind
    title: str
    body: str
    created_at: datetime
    read: bool
    account_id: str | None = None

    @classmethod
    def of(cls, n: Notification) -> "NotificationOut":
        return cls(
            id=str(n.id),
            kind=n.kind,
            title=n.title,
            body=n.body,
            created_at=n.created_at,
            read=n.read,
            account_id=str(n.account_id) if n.account_id else None,
        )


class ActivityBreakdown(CamelModel):
    """Кольцевая диаграмма на дашборде. Статусы ТЗ сведены к трём группам:
    активные / на паузе и прогреве / забаненные и теневой бан."""

    active: int
    inactive: int
    error: int


class OverviewStats(CamelModel):
    accounts_active: int
    projects_total: int
    posts_in_period: int
    views_in_period: int
    views_delta_pct: float
    activity: ActivityBreakdown


class Metric(CamelModel):
    value: int
    delta_pct: float


class SeriesPoint(CamelModel):
    date: datetime
    views: int


class TopAccount(CamelModel):
    account_id: str
    views: int


class AnalyticsSummary(CamelModel):
    views: Metric
    likes: Metric
    comments: Metric
    followers: Metric
    series: list[SeriesPoint]
    top_accounts: list[TopAccount]
