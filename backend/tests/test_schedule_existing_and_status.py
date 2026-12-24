"""Раскладка считается с оглядкой на календарь и на состояние аккаунта.

Два пробела, найденные при разборе макетов 11.09.2026:

* планировщик разводил только собственные времена и не смотрел, что у
  аккаунта уже стоит — пачка могла встать вплотную к посту, поставленному
  раньше вручную;
* статус аккаунта не проверялся вовсе (`AccountStatus` был импортирован и не
  использован) — публикация молча уходила на приостановленный аккаунт.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import Account, AccountStatus, Post, PostStatus, Video
from tests.test_posts import make_account, make_ready_project

START = datetime(2099, 6, 1, 10, 0, tzinfo=UTC)


async def _пачка(client, сколько: int) -> list[int]:
    return [int(await make_ready_project(client)) for _ in range(сколько)]


async def _план(client, **поля) -> dict:
    тело = {"dryRun": True, "startAt": START.isoformat(), **поля}
    ответ = await client.post("/posts/schedule/plan", json=тело)
    assert ответ.status_code == 200, ответ.text
    return ответ.json()


def _времена(итог: dict) -> list[datetime]:
    return sorted(datetime.fromisoformat(п["scheduledTime"]) for п in итог["items"])


async def _поставить_пост(login: str, когда: datetime) -> None:
    """Положить в календарь публикацию, поставленную «раньше и вручную»."""
    async with SessionMaker() as session:
        account = await session.scalar(select(Account).where(Account.login == login))
        video = await session.scalar(select(Video).order_by(Video.id))
        session.add(
            Post(
                account_id=account.id,
                video_id=video.id,
                platform=account.platform,
                caption="уже стоит",
                scheduled_time=когда,
                status=PostStatus.scheduled,
            )
        )
        await session.commit()


async def _сменить_статус(login: str, статус: AccountStatus) -> None:
    async with SessionMaker() as session:
        account = await session.scalar(select(Account).where(Account.login == login))
        account.status = статус
        await session.commit()


# ── Уже стоящие публикации ──────────────────────────────────────────────────


async def test_batch_steps_away_from_existing_posts(auth_client):
    """Пачка не встаёт вплотную к тому, что уже запланировано."""
    account = await make_account(auth_client, "busy_acc")
    ролики = await _пачка(auth_client, 4)
    # Ровно туда, куда пачка встала бы сама.
    await _поставить_пост("busy_acc", START)

    итог = await _план(
        auth_client, accountId=account, videoIds=ролики,
        mode="interval", everyHours=3, randomizeMinutes=0,
    )

    промежуток = timedelta(minutes=settings.posts_min_gap_minutes)
    for м in _времена(итог):
        assert abs(м - START) >= промежуток, f"{м} встало вплотную к чужой публикации"


async def test_shifting_is_reported(auth_client):
    """Сдвиг не молчаливый: пользователь просил другое время."""
    account = await make_account(auth_client, "told_acc")
    ролики = await _пачка(auth_client, 3)
    await _поставить_пост("told_acc", START)

    итог = await _план(
        auth_client, accountId=account, videoIds=ролики,
        mode="interval", everyHours=3, randomizeMinutes=0,
    )

    assert any("уже стоят" in п for п in итог["warnings"]), итог["warnings"]


async def test_own_gap_survives_the_detour(auth_client):
    """Обходя чужие публикации, пачка не слипается внутри себя."""
    account = await make_account(auth_client, "chain_acc")
    ролики = await _пачка(auth_client, 5)
    # Стена из чужих постов подряд — обход каждого толкает нас к следующему.
    for сдвиг in range(4):
        await _поставить_пост("chain_acc", START + timedelta(hours=сдвиг))

    итог = await _план(
        auth_client, accountId=account, videoIds=ролики,
        mode="interval", everyHours=1, randomizeMinutes=0,
    )

    промежуток = timedelta(minutes=settings.posts_min_gap_minutes)
    времена = _времена(итог)
    for а, б in zip(времена, времена[1:]):
        assert б - а >= промежуток, f"{а} и {б} ближе допустимого"


async def test_avoidance_can_be_switched_off(auth_client):
    """Выключенный обход возвращает прежнее поведение."""
    account = await make_account(auth_client, "off_acc")
    ролики = await _пачка(auth_client, 3)
    await _поставить_пост("off_acc", START)

    итог = await _план(
        auth_client, accountId=account, videoIds=ролики,
        mode="interval", everyHours=3, randomizeMinutes=0, avoidExisting=False,
    )

    assert _времена(итог)[0] == START, "без обхода первая публикация должна остаться на старте"
    assert not any("уже стоят" in п for п in итог["warnings"])


async def test_only_scheduled_posts_block_the_slot(auth_client):
    """Отменённая публикация место не занимает."""
    account = await make_account(auth_client, "cancelled_acc")
    ролики = await _пачка(auth_client, 3)
    await _поставить_пост("cancelled_acc", START)
    async with SessionMaker() as session:
        пост = await session.scalar(
            select(Post).where(Post.caption == "уже стоит").order_by(Post.id.desc())
        )
        пост.status = PostStatus.cancelled
        await session.commit()

    итог = await _план(
        auth_client, accountId=account, videoIds=ролики,
        mode="interval", everyHours=3, randomizeMinutes=0,
    )

    assert _времена(итог)[0] == START


async def test_other_accounts_posts_do_not_interfere(auth_client):
    """Чужой аккаунт нам не мешает: промежуток считается на аккаунт."""
    сосед = await make_account(auth_client, "neighbour_acc")  # noqa: F841
    свой = await make_account(auth_client, "own_acc")
    ролики = await _пачка(auth_client, 3)
    await _поставить_пост("neighbour_acc", START)

    итог = await _план(
        auth_client, accountId=свой, videoIds=ролики,
        mode="interval", everyHours=3, randomizeMinutes=0,
    )

    assert _времена(итог)[0] == START


# ── Состояние аккаунта ──────────────────────────────────────────────────────


async def test_paused_account_is_skipped(auth_client):
    """На приостановленный аккаунт не ставим, и говорим об этом."""
    рабочий = await make_account(auth_client, "live_acc")
    пауза = await make_account(auth_client, "paused_acc")
    await _сменить_статус("paused_acc", AccountStatus.paused)
    ролики = await _пачка(auth_client, 4)

    итог = await _план(
        auth_client, accountIds=[рабочий, пауза], videoIds=ролики,
        mode="interval", everyHours=3, randomizeMinutes=0,
    )

    логины = {a["login"] for a in итог["accounts"]}
    assert логины == {"live_acc"}
    assert итог["total"] == 4, "ролики пропущенного должны уйти оставшимся"
    assert any("не в работе" in п for п in итог["warnings"]), итог["warnings"]


async def test_banned_account_is_skipped_even_when_asked_not_to(auth_client):
    """Заблокированный пропускается всегда: публикация туда не пройдёт."""
    рабочий = await make_account(auth_client, "ok_acc")
    бан = await make_account(auth_client, "banned_acc")
    await _сменить_статус("banned_acc", AccountStatus.banned)
    ролики = await _пачка(auth_client, 4)

    итог = await _план(
        auth_client, accountIds=[рабочий, бан], videoIds=ролики,
        mode="interval", everyHours=3, randomizeMinutes=0,
        skipInactiveAccounts=False,
    )

    assert {a["login"] for a in итог["accounts"]} == {"ok_acc"}
    assert any("аблокирован" in п for п in итог["warnings"]), итог["warnings"]


async def test_inactive_can_be_kept_on_request(auth_client):
    """Выключенный тумблер ставит и на неактивные — но не молча."""
    рабочий = await make_account(auth_client, "keep_live")
    пауза = await make_account(auth_client, "keep_paused")
    await _сменить_статус("keep_paused", AccountStatus.paused)
    ролики = await _пачка(auth_client, 4)

    итог = await _план(
        auth_client, accountIds=[рабочий, пауза], videoIds=ролики,
        mode="interval", everyHours=3, randomizeMinutes=0,
        skipInactiveAccounts=False,
    )

    assert {a["login"] for a in итог["accounts"]} == {"keep_live", "keep_paused"}
    assert any("как просили" in п for п in итог["warnings"]), итог["warnings"]


async def test_warming_up_account_is_not_skipped(auth_client):
    """Прогрев ограничивает темп, а не запрещает публиковать."""
    account = await make_account(auth_client, "warm_acc")
    await _сменить_статус("warm_acc", AccountStatus.warming_up)
    ролики = await _пачка(auth_client, 3)

    итог = await _план(
        auth_client, accountIds=[account], videoIds=ролики,
        mode="interval", everyHours=3, randomizeMinutes=0,
    )

    assert итог["total"] == 3
    assert not any("не в работе" in п for п in итог["warnings"]), итог["warnings"]


async def test_all_accounts_unusable_is_refused(auth_client):
    """Ставить некуда — отказ с внятным текстом, а не пустая пачка."""
    пауза = await make_account(auth_client, "dead_one")
    бан = await make_account(auth_client, "dead_two")
    await _сменить_статус("dead_one", AccountStatus.paused)
    await _сменить_статус("dead_two", AccountStatus.banned)
    ролики = await _пачка(auth_client, 2)

    ответ = await auth_client.post(
        "/posts/schedule/plan",
        json={
            "accountIds": [пауза, бан], "videoIds": ролики,
            "startAt": START.isoformat(), "mode": "interval", "everyHours": 3,
        },
    )

    assert ответ.status_code == 422, ответ.text
    assert "не осталось аккаунтов" in ответ.json()["detail"].lower()
