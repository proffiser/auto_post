"""A/B-тесты шаблонов (ТЗ 6.1).

Два проекта уходят на разные аккаунты, через сутки сравниваем охват и
показываем победителя. Отдельной таблицы нет — тест живёт в поле
`posts.ab_test_group`, которое ТЗ 1.1 предусмотрело заранее: публикация помечается
именем теста и веткой, а всё остальное считается запросом.

Формат метки: `<имя теста>:<ветка>`. Имя задаёт пользователь, ветки — `A` и `B`.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Account, Post, PostStatus

MODULE = "ab_tests"

SEPARATOR = ":"
# Раньше суток сравнивать нечего: охват свежей публикации ещё набирается.
SETTLE_HOURS = 24
# Разница меньше этой доли — считаем ничьей, а не победой.
MIN_ADVANTAGE = 0.1


def label(test_name: str, branch: str) -> str:
    return f"{test_name.strip()}{SEPARATOR}{branch.strip().upper()}"


def parse(raw: str | None) -> tuple[str, str] | None:
    if not raw or SEPARATOR not in raw:
        return None
    name, branch = raw.split(SEPARATOR, 1)
    if not name.strip() or not branch.strip():
        return None
    return name.strip(), branch.strip().upper()


@dataclass(slots=True)
class BranchResult:
    branch: str
    posts: int
    views: int
    likes: int
    comments: int

    @property
    def views_per_post(self) -> float:
        return self.views / self.posts if self.posts else 0.0


@dataclass(slots=True)
class TestResult:
    name: str
    branches: list[BranchResult]
    winner: str | None
    settled: bool
    reason: str


def summarize(name: str, posts: list[Post], now: datetime | None = None) -> TestResult:
    """Свести публикации теста в результат.

    Победителем считаем ветку с большим средним охватом на публикацию —
    сравнивать суммы нельзя: в ветках может оказаться разное число аккаунтов.
    """
    now = now or datetime.now(UTC)
    grouped: dict[str, list[Post]] = {}
    for post in posts:
        parsed = parse(post.ab_test_group)
        if parsed and parsed[0] == name:
            grouped.setdefault(parsed[1], []).append(post)

    branches = [
        BranchResult(
            branch=branch,
            posts=len(items),
            views=sum(_stat(p, "views") for p in items),
            likes=sum(_stat(p, "likes") for p in items),
            comments=sum(_stat(p, "comments") for p in items),
        )
        for branch, items in sorted(grouped.items())
    ]

    published = [p for p in posts if p.status is PostStatus.published and p.actual_time]
    youngest = max((_as_utc(p.actual_time) for p in published), default=None)
    settled = bool(youngest) and (now - youngest) >= timedelta(hours=SETTLE_HOURS)

    if len(branches) < 2:
        return TestResult(name, branches, None, settled, "нужны обе ветки")
    if not published:
        return TestResult(name, branches, None, False, "публикаций ещё не было")
    if not settled:
        return TestResult(
            name, branches, None, False,
            f"итог считаем через {SETTLE_HOURS} часов после последней публикации",
        )

    best, second = sorted(branches, key=lambda b: b.views_per_post, reverse=True)[:2]
    if second.views_per_post and (
        best.views_per_post - second.views_per_post
    ) / second.views_per_post < MIN_ADVANTAGE:
        return TestResult(name, branches, None, True, "разница в пределах погрешности")
    if not best.views_per_post:
        return TestResult(name, branches, None, True, "просмотров пока нет")

    return TestResult(
        name, branches, best.branch, True,
        f"ветка {best.branch}: {best.views_per_post:.0f} просмотров на публикацию "
        f"против {second.views_per_post:.0f}",
    )


def _stat(post: Post, field: str) -> int:
    return int((post.stats_json or {}).get(field, 0) or 0)


def _as_utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


async def load_posts(session: AsyncSession, user_id: UUID, name: str) -> list[Post]:
    """Публикации теста по всем аккаунтам пользователя."""
    posts = list(
        await session.scalars(
            select(Post)
            .join(Account, Account.id == Post.account_id)
            .where(Account.user_id == user_id, Post.ab_test_group.is_not(None))
        )
    )
    return [p for p in posts if (parse(p.ab_test_group) or ("",))[0] == name]


async def list_names(session: AsyncSession, user_id: UUID) -> list[str]:
    rows = await session.scalars(
        select(Post.ab_test_group)
        .join(Account, Account.id == Post.account_id)
        .where(Account.user_id == user_id, Post.ab_test_group.is_not(None))
        .distinct()
    )
    names = {parsed[0] for raw in rows if (parsed := parse(raw))}
    return sorted(names)
