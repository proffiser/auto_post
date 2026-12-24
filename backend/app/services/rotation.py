"""Ротация аккаунтов внутри группы (ТЗ 3.3, 4.2).

Аккаунт улетел в бан или теневой бан — запланированные с него публикации
переносятся на живой аккаунт той же группы `group_tag`. Некуда переносить —
публикации остаются на месте, а владелец получает уведомление: молча терять
запланированное нельзя.
"""

from uuid import UUID

from loguru import logger
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Account, AccountStatus, Post, PostStatus

MODULE = "posting"


async def find_replacement(session: AsyncSession, account: Account) -> Account | None:
    """Живой аккаунт той же группы с наименьшей нагрузкой."""
    if not account.group_tag:
        return None

    candidates = list(
        await session.scalars(
            select(Account).where(
                Account.user_id == account.user_id,
                Account.group_tag == account.group_tag,
                Account.status == AccountStatus.active,
                Account.id != account.id,
            )
        )
    )
    if not candidates:
        return None

    # Равномернее по группе: берём того, у кого меньше всего в очереди.
    loads: dict[UUID, int] = {}
    for candidate in candidates:
        loads[candidate.id] = (
            await session.scalar(
                select(func.count())
                .select_from(Post)
                .where(
                    Post.account_id == candidate.id,
                    Post.status == PostStatus.scheduled,
                )
            )
            or 0
        )
    return min(candidates, key=lambda item: loads[item.id])


async def move_scheduled_posts(
    session: AsyncSession, source: Account, target: Account
) -> int:
    """Перевести запланированные публикации на другой аккаунт."""
    posts = list(
        await session.scalars(
            select(Post).where(
                Post.account_id == source.id, Post.status == PostStatus.scheduled
            )
        )
    )
    for post in posts:
        post.account_id = target.id
        post.platform = target.platform
    if posts:
        logger.bind(module=MODULE).info(
            f"Ротация: {len(posts)} публикаций переехали с {source.login} на {target.login}"
        )
    return len(posts)


async def rotate(session: AsyncSession, account: Account) -> tuple[Account | None, int]:
    """Найти замену и перенести очередь.

    Возвращает (аккаунт-замену или None, сколько публикаций затронуто).
    """
    replacement = await find_replacement(session, account)
    if replacement is not None:
        return replacement, await move_scheduled_posts(session, account, replacement)

    # Замены нет — снимаем очередь с расписания (ТЗ 4.2: «если некуда —
    # пауза + уведомление»). Держать её в scheduled нельзя: сканер будет
    # брать публикации раз за разом и упираться в выбывший аккаунт.
    pending = list(
        await session.scalars(
            select(Post).where(
                Post.account_id == account.id, Post.status == PostStatus.scheduled
            )
        )
    )
    for post in pending:
        post.status = PostStatus.cancelled
        post.error_message = (
            f"Аккаунт {account.login} выбыл из работы, заменить его в группе "
            f"«{account.group_tag or 'без группы'}» некем"
        )
    if pending:
        logger.bind(module=MODULE).warning(
            f"Ротация: замены для {account.login} нет, {len(pending)} публикаций "
            f"сняты с расписания"
        )
    return None, len(pending)
