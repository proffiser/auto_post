"""Просмотры рилсов аккаунта — одним заходом.

Штатный сбор метрик выключен (`MONITORING_ENABLED=false`), а сравнить свежую
публикацию с предыдущими надо. Скрипт берёт готовый `read_reel_views` из
публикатора: он открывает вкладку «Рилсы» профиля и снимает счётчик с каждой
плитки, то есть возвращает разом и новый ролик, и старые — сравнение выходит
без отдельного захода за каждым.

Один визит в аккаунт на весь отчёт: лишние браузерные сессии на аккаунте,
у которого и так разбираются проблемы с раздачей, нам не нужны.
"""

import argparse
import asyncio
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.db.base import SessionMaker  # noqa: E402
from app.db.models import Account, Post  # noqa: E402
from app.services.monitoring import credentials  # noqa: E402
from app.services.publisher import SocialMediaPublisher  # noqa: E402


async def данные(логин: str):
    """Учётка для публикатора и известные нам публикации этого аккаунта."""
    async with SessionMaker() as session:
        account = await session.scalar(select(Account).where(Account.login == логин))
        if account is None:
            raise SystemExit(f"Аккаунт {логин} не найден")
        посты = list(
            await session.scalars(
                select(Post)
                .where(Post.account_id == account.id, Post.post_url.is_not(None))
                .order_by(Post.scheduled_time.desc())
                .limit(12)
            )
        )
        сведения = [
            {
                "id": пост.id,
                "url": пост.post_url or "",
                "время": пост.actual_time or пост.scheduled_time,
            }
            for пост in посты
        ]
        return credentials(account), сведения


def код_рилса(url: str) -> str:
    часть = url.split("/reel/")
    return часть[1].strip("/").split("/")[0] if len(часть) > 1 else ""


def main() -> int:
    parser = argparse.ArgumentParser(description="Снять просмотры рилсов аккаунта")
    parser.add_argument("--login", required=True)
    доводы = parser.parse_args()

    account, посты = asyncio.run(данные(доводы.login))

    with SocialMediaPublisher(account) as pub:
        pub.login()
        просмотры = pub.read_reel_views()

    сейчас = datetime.now(UTC)
    print(f"снято: {сейчас:%Y-%m-%d %H:%M} UTC, рилсов в сетке: {len(просмотры)}")
    print("")
    print(f"{'пост':>5}  {'код':<14} {'просмотры':>10}  возраст")
    print("-" * 52)

    известные = set()
    for пост in посты:
        код = код_рилса(пост["url"])
        известные.add(код)
        число = просмотры.get(код)
        часов = (сейчас - пост["время"]).total_seconds() / 3600 if пост["время"] else 0
        возраст = f"{часов:.1f} ч" if часов < 48 else f"{часов / 24:.1f} дн"
        print(f"{пост['id']:>5}  {код:<14} {'—' if число is None else число:>10}  {возраст}")

    прочие = {к: в for к, в in просмотры.items() if к not in известные}
    if прочие:
        print("")
        print("в сетке есть, но в базе не числятся:")
        for код, число in прочие.items():
            print(f"       {код:<14} {число:>10}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
