"""Пачка на несколько аккаунтов: раздача роликов и поаккаунтные потолки.

Главное, что здесь проверяется, — расчёт остаётся **поаккаунтным**. Оба
потолка привязаны к аккаунту: ступень прогрева считается от даты его
создания, промежуток — тоже его. Общая раскладка «на всех» подогнала бы под
одно число вчерашний аккаунт и полугодовой, и прогрев перестал бы работать.

Режимов раздачи два: `spread` — каждый ролик выходит один раз, аккаунты делят
пачку (по умолчанию); `copy` — каждый ролик выходит на каждом аккаунте.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import Account, Post, PostStatus
from tests.test_posts import make_account, make_ready_project

START = "2099-06-01T10:00:00+00:00"


async def _пачка(client, сколько: int) -> list[int]:
    return [int(await make_ready_project(client)) for _ in range(сколько)]


async def _план(client, **поля) -> dict:
    ответ = await client.post("/posts/schedule/plan", json={"dryRun": True, **поля})
    assert ответ.status_code == 200, ответ.text
    return ответ.json()


def _по_аккаунтам(итог: dict) -> dict[str, int]:
    счёт: dict[str, int] = {}
    for п in итог["items"]:
        счёт[п["accountLogin"]] = счёт.get(п["accountLogin"], 0) + 1
    return счёт


# ── Раздача ─────────────────────────────────────────────────────────────────


async def test_spread_delivers_each_video_once(auth_client):
    """По умолчанию ролики делятся между аккаунтами, а не размножаются."""
    первый = await make_account(auth_client, "acc_one")
    второй = await make_account(auth_client, "acc_two")
    ролики = await _пачка(auth_client, 6)

    итог = await _план(
        auth_client, accountIds=[первый, второй], videoIds=ролики,
        startAt=START, mode="interval", everyHours=3, randomizeMinutes=0,
    )

    assert итог["total"] == 6, "каждый ролик должен выйти ровно один раз"
    assert итог["distribution"] == "spread"
    assert _по_аккаунтам(итог) == {"acc_one": 3, "acc_two": 3}
    # Один и тот же ролик не должен попасть на два аккаунта.
    assert len({п["videoId"] for п in итог["items"]}) == 6


async def test_copy_duplicates_every_video(auth_client):
    """Режим размножения выкладывает каждый ролик на каждом аккаунте."""
    первый = await make_account(auth_client, "copy_one")
    второй = await make_account(auth_client, "copy_two")
    ролики = await _пачка(auth_client, 4)

    итог = await _план(
        auth_client, accountIds=[первый, второй], videoIds=ролики,
        startAt=START, mode="interval", everyHours=3,
        randomizeMinutes=0, distribution="copy",
    )

    assert итог["total"] == 8, "4 ролика × 2 аккаунта"
    assert _по_аккаунтам(итог) == {"copy_one": 4, "copy_two": 4}


async def test_spread_is_round_robin_not_blocks(auth_client):
    """Раздача идёт по кругу: первому аккаунту не достаётся вся голова пачки.

    Ролики обычно грузят в порядке важности, и раздача блоками отдала бы
    остальным аккаунтам одни хвосты.
    """
    первый = await make_account(auth_client, "rr_one")
    второй = await make_account(auth_client, "rr_two")
    ролики = await _пачка(auth_client, 4)

    итог = await _план(
        auth_client, accountIds=[первый, второй], videoIds=ролики,
        startAt=START, mode="interval", everyHours=3, randomizeMinutes=0,
    )

    досталось = {п["accountLogin"]: set() for п in итог["items"]}
    for п in итог["items"]:
        досталось[п["accountLogin"]].add(п["videoId"])

    assert ролики[0] in досталось["rr_one"]
    assert ролики[1] in досталось["rr_two"], "второй ролик должен уйти второму аккаунту"


async def test_fewer_videos_than_accounts_is_reported(auth_client):
    """Аккаунт, которому ничего не досталось, не молчит."""
    первый = await make_account(auth_client, "few_one")
    второй = await make_account(auth_client, "few_two")
    третий = await make_account(auth_client, "few_three")
    ролики = await _пачка(auth_client, 2)

    итог = await _план(
        auth_client, accountIds=[первый, второй, третий], videoIds=ролики,
        startAt=START, mode="interval", everyHours=3, randomizeMinutes=0,
    )

    assert итог["total"] == 2
    assert any("ничего не досталось" in п for п in итог["warnings"]), итог["warnings"]
    assert "few_three" in " ".join(итог["warnings"])


# ── Потолки считаются каждому свои ──────────────────────────────────────────


async def test_warmup_ceiling_is_per_account(auth_client, monkeypatch):
    """Молодой аккаунт получает свою ступень, зрелый — не получает её вовсе."""
    monkeypatch.setattr(settings, "warmup_ramp", "1,2,3")
    monkeypatch.setattr(settings, "warmup_days", 3)

    молодой = await make_account(auth_client, "fresh_acc")
    зрелый = await make_account(auth_client, "mature_acc")
    # Зрелому сдвигаем дату создания и снимаем статус прогрева.
    async with SessionMaker() as session:
        строка = await session.scalar(
            select(Account).where(Account.login == "mature_acc")
        )
        строка.created_at = datetime.now(UTC) - timedelta(days=90)
        строка.status = строка.status.__class__.active
        await session.commit()

    ролики = await _пачка(auth_client, 12)
    итог = await _план(
        auth_client, accountIds=[молодой, зрелый], videoIds=ролики,
        startAt=datetime.now(UTC).replace(microsecond=0).isoformat(),
        mode="interval", perDay=6, randomizeMinutes=0,
    )

    по_логину = {a["login"]: a for a in итог["accounts"]}
    assert по_логину["fresh_acc"]["perDay"] == 1, "ступень прогрева не применилась"
    assert по_логину["mature_acc"]["perDay"] == 6, "зрелому урезали темп без причины"


async def test_warnings_name_the_account(auth_client, monkeypatch):
    """При нескольких аккаунтах предупреждение говорит, про кого оно."""
    monkeypatch.setattr(settings, "warmup_ramp", "2,3,4")
    первый = await make_account(auth_client, "named_one")
    второй = await make_account(auth_client, "named_two")
    ролики = await _пачка(auth_client, 10)

    итог = await _план(
        auth_client, accountIds=[первый, второй], videoIds=ролики,
        startAt=datetime.now(UTC).replace(microsecond=0).isoformat(),
        mode="interval", perDay=5, randomizeMinutes=0,
    )

    прогрев = [п for п in итог["warnings"] if "прогрев" in п.lower()]
    assert прогрев, итог["warnings"]
    assert all(п.startswith("@") for п in прогрев), f"без имени аккаунта: {прогрев}"


async def test_accounts_do_not_publish_at_the_same_minute(auth_client):
    """Аккаунты разводятся по времени: синхронный залп виден без анализа."""
    первый = await make_account(auth_client, "sync_one")
    второй = await make_account(auth_client, "sync_two")
    третий = await make_account(auth_client, "sync_three")
    ролики = await _пачка(auth_client, 6)

    итог = await _план(
        auth_client, accountIds=[первый, второй, третий], videoIds=ролики,
        startAt=START, mode="interval", everyHours=3, randomizeMinutes=0,
    )

    первые: dict[str, datetime] = {}
    for п in итог["items"]:
        логин = п["accountLogin"]
        момент = datetime.fromisoformat(п["scheduledTime"])
        первые[логин] = min(первые.get(логин, момент), момент)

    assert len(set(первые.values())) == 3, f"старты совпали: {первые}"


# ── Применение ──────────────────────────────────────────────────────────────


async def test_batch_covers_all_accounts_and_cancels_at_once(auth_client):
    """Пачка — один объект: создаётся и снимается целиком, а не по аккаунту."""
    первый = await make_account(auth_client, "batch_one")
    второй = await make_account(auth_client, "batch_two")
    ролики = await _пачка(auth_client, 6)

    ответ = await auth_client.post(
        "/posts/schedule/plan",
        json={
            "accountIds": [первый, второй], "videoIds": ролики, "startAt": START,
            "mode": "interval", "everyHours": 3, "dryRun": False,
        },
    )
    assert ответ.status_code == 200, ответ.text
    итог = ответ.json()
    assert итог["created"] == 6
    пачка = UUID(итог["batchId"])

    async with SessionMaker() as session:
        аккаунтов = await session.scalar(
            select(func.count(func.distinct(Post.account_id))).where(Post.batch_id == пачка)
        )
    assert аккаунтов == 2, "пачка должна лечь на оба аккаунта"

    снято = (await auth_client.delete(f"/posts/batch/{пачка}")).json()
    assert снято["cancelled"] == 6

    async with SessionMaker() as session:
        осталось = await session.scalar(
            select(func.count())
            .select_from(Post)
            .where(Post.batch_id == пачка, Post.status == PostStatus.scheduled)
        )
    assert осталось == 0


async def test_single_account_response_is_unchanged(auth_client):
    """Одиночный вызов по-старому: `accountId` строкой продолжает работать."""
    account = await make_account(auth_client, "legacy_acc")
    ролики = await _пачка(auth_client, 4)

    итог = await _план(
        auth_client, accountId=account, videoIds=ролики, startAt=START,
        mode="interval", everyHours=3, randomizeMinutes=0,
    )

    assert len(итог["items"]) == 4
    assert итог["total"] == 4
    assert len(итог["accounts"]) == 1
    # Имя аккаунта к предупреждениям одиночного вызова не приписывается —
    # приписывать некому, аккаунт и так один.
    assert all(not п.startswith("@") for п in итог["warnings"]), итог["warnings"]


async def test_unknown_account_in_the_list_is_refused(auth_client):
    """Чужой аккаунт в списке — отказ до расчёта, а не молчаливый пропуск."""
    свой = await make_account(auth_client, "mine_acc")
    ролики = await _пачка(auth_client, 2)

    ответ = await auth_client.post(
        "/posts/schedule/plan",
        json={
            "accountIds": [свой, "b3b7c2f0-0000-4000-8000-000000000000"],
            "videoIds": ролики, "startAt": START, "mode": "interval", "everyHours": 3,
        },
    )
    assert ответ.status_code == 404, ответ.text


async def test_empty_account_list_is_refused(auth_client):
    """Без аккаунтов раскладывать некуда."""
    ролики = await _пачка(auth_client, 2)

    ответ = await auth_client.post(
        "/posts/schedule/plan",
        json={"accountIds": [], "videoIds": ролики, "startAt": START, "mode": "interval"},
    )
    assert ответ.status_code == 422, ответ.text


async def test_unknown_distribution_is_refused(auth_client):
    """Режим раздачи из головы — отказ с внятным текстом."""
    account = await make_account(auth_client, "mode_acc")
    ролики = await _пачка(auth_client, 2)

    ответ = await auth_client.post(
        "/posts/schedule/plan",
        json={
            "accountIds": [account], "videoIds": ролики, "startAt": START,
            "mode": "interval", "everyHours": 3, "distribution": "мультиплекс",
        },
    )
    assert ответ.status_code == 422, ответ.text
    assert "раздач" in ответ.json()["detail"].lower()
