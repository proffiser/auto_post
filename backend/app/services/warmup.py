"""Прогрев новых аккаунтов: ограничение темпа собственных публикаций.

Браузерные просмотры, лайки и пробные подписки живут отдельно в
`warmup_activity.py`. Здесь только дневной предел публикаций и перевод
аккаунта в `active` после окончания начального периода.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import Account, AccountStatus, NotificationKind, Post, PostStatus
from app.services.notifications import notify

MODULE = "posting"


def ramp() -> list[int]:
    """Сколько публикаций в день разрешено по дням прогрева."""
    values = []
    for chunk in settings.warmup_ramp.split(","):
        chunk = chunk.strip()
        if chunk.isdigit():
            values.append(int(chunk))
    return values or [1]


def daily_limit(account: Account, now: datetime | None = None) -> int | None:
    """Лимит публикаций на сегодня. None — ограничений нет."""
    if account.status is not AccountStatus.warming_up:
        return None

    now = now or datetime.now(UTC)
    created = account.created_at
    created = created if created.tzinfo else created.replace(tzinfo=UTC)
    day = (now - created).days
    steps = ramp()
    if day < 0 or day >= len(steps):
        return None
    return steps[day]


async def allowed_now(session: AsyncSession, account: Account, now: datetime | None = None) -> bool:
    """Можно ли брать ещё одну публикацию этого аккаунта сегодня."""
    limit = daily_limit(account, now)
    if limit is None:
        return True

    now = now or datetime.now(UTC)
    since = now - timedelta(days=1)
    published = (
        await session.scalar(
            select(func.count())
            .select_from(Post)
            .where(
                Post.account_id == account.id,
                Post.status == PostStatus.published,
                Post.actual_time >= since,
            )
        )
        or 0
    )
    return published < limit


async def finish_if_ready(
    session: AsyncSession, account: Account, now: datetime | None = None
) -> bool:
    """Перевести аккаунт в рабочий режим, если срок прогрева вышел."""
    if account.status is not AccountStatus.warming_up:
        return False

    now = now or datetime.now(UTC)
    created = account.created_at
    created = created if created.tzinfo else created.replace(tzinfo=UTC)
    if (now - created) < timedelta(days=settings.warmup_days):
        return False

    account.status = AccountStatus.active
    await notify(
        session,
        account.user_id,
        NotificationKind.success,
        "Прогрев завершён",
        f"{account.login}: аккаунт публикует без ограничений по темпу.",
        account_id=account.id,
        telegram=True,
    )
    return True


async def finish_ready_accounts(session: AsyncSession) -> int:
    """Пройтись по всем прогревающимся аккаунтам — вызывается сканером."""
    accounts = list(
        await session.scalars(
            select(Account).where(Account.status == AccountStatus.warming_up)
        )
    )
    return sum([await finish_if_ready(session, account) for account in accounts])
