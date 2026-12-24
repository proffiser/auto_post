"""Раскладка пачки видео по времени (П1-П12).

Проверяется расчёт и его границы, а не постинг: модуль только создаёт
публикации со `scheduled_time`, исполняет их прежний `scan_due_posts`.
"""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import Account, AccountStatus, Post, PostStatus
from tests.test_posts import make_account, make_ready_project


async def _пачка(client, сколько: int) -> list[int]:
    """Готовые ролики: планировщик берёт только смонтированные."""
    return [int(await make_ready_project(client)) for _ in range(сколько)]


async def _план(client, **поля) -> dict:
    тело = {"dryRun": True, **поля}
    ответ = await client.post("/posts/schedule/plan", json=тело)
    assert ответ.status_code == 200, ответ.text
    return ответ.json()


def _времена(итог: dict) -> list[datetime]:
    return [datetime.fromisoformat(п["scheduledTime"]) for п in итог["items"]]


async def _постов() -> int:
    async with SessionMaker() as session:
        return await session.scalar(select(func.count()).select_from(Post)) or 0


START = "2099-06-01T10:00:00+00:00"


# ── П1. Режим интервала ─────────────────────────────────────────────────────


async def test_p1_interval_step(auth_client):
    """10 роликов каждые 3 часа: шаг выдержан, первый — в стартовое время."""
    account = await make_account(auth_client, "p1")
    ролики = await _пачка(auth_client, 10)

    итог = await _план(
        auth_client, accountId=account, videoIds=ролики, startAt=START,
        mode="interval", everyHours=3, randomizeMinutes=0,
    )

    времена = _времена(итог)
    assert len(времена) == 10
    assert времена[0] == datetime.fromisoformat(START)
    шаги = {round((б - а).total_seconds() / 3600) for а, б in zip(времена, времена[1:])}
    assert шаги == {3}, f"шаги вышли {шаги}"


# ── П2. «M раз в день» ──────────────────────────────────────────────────────


async def test_p2_times_per_day(auth_client):
    """10 роликов по 3 в день расходятся примерно за 4 дня."""
    account = await make_account(auth_client, "p2")
    ролики = await _пачка(auth_client, 10)

    итог = await _план(
        auth_client, accountId=account, videoIds=ролики, startAt=START,
        mode="interval", perDay=3, randomizeMinutes=0,
    )

    assert итог["perDay"] == 3
    assert итог["spanDays"] == 4
    по_дням: dict = {}
    for м in _времена(итог):
        по_дням[м.date()] = по_дням.get(м.date(), 0) + 1
    assert max(по_дням.values()) <= 3, f"в какой-то день больше трёх: {по_дням}"


# ── П3. Режим слотов ────────────────────────────────────────────────────────


async def test_p3_slots(auth_client):
    """9 роликов по трём слотам: ровно по три в день, времена совпадают."""
    account = await make_account(auth_client, "p3")
    ролики = await _пачка(auth_client, 9)

    итог = await _план(
        auth_client, accountId=account, videoIds=ролики, startAt="2099-06-01T00:00:00+00:00",
        mode="slots", slots=["10:00", "15:00", "20:00"], randomizeMinutes=0,
    )

    времена = _времена(итог)
    assert len(времена) == 9
    по_дням: dict = {}
    for м in времена:
        по_дням.setdefault(м.date(), []).append(м.strftime("%H:%M"))
    assert len(по_дням) == 3, f"дней вышло {len(по_дням)}"
    for день, часы in по_дням.items():
        assert sorted(часы) == ["10:00", "15:00", "20:00"], f"{день}: {часы}"


# ── П4. Связанные поля ──────────────────────────────────────────────────────


async def test_p4_per_day_and_span_are_reversible(auth_client):
    """per_day=5 на 50 роликах даёт span=10, и наоборот."""
    account = await make_account(auth_client, "p4")
    ролики = list(range(1, 51))  # расчёту хватает идентификаторов
    async with SessionMaker() as session:  # noqa: F841 — только чтобы не мешать
        pass

    # Настоящие ролики для превью не нужны: dry_run их всё равно проверяет,
    # поэтому берём реальные, но экономно — по одному на каждый.
    ролики = await _пачка(auth_client, 50)

    прямой = await _план(
        auth_client, accountId=account, videoIds=ролики, startAt=START,
        mode="interval", perDay=5, randomizeMinutes=0,
    )
    обратный = await _план(
        auth_client, accountId=account, videoIds=ролики, startAt=START,
        mode="interval", spanDays=10, randomizeMinutes=0,
    )

    assert прямой["perDay"] == 5 and прямой["spanDays"] == 10
    assert обратный["perDay"] == 5 and обратный["spanDays"] == 10


# ── П5. Потолок площадки ────────────────────────────────────────────────────


async def test_p5_platform_gap_caps_per_day(auth_client, monkeypatch):
    """Просят чаще, чем позволяет промежуток, — пересчёт с предупреждением."""
    monkeypatch.setattr(settings, "posts_min_gap_minutes", 96)  # 15 в сутки
    account = await make_account(auth_client, "p5")
    ролики = await _пачка(auth_client, 50)

    итог = await _план(
        auth_client, accountId=account, videoIds=ролики, startAt=START,
        mode="interval", perDay=25, randomizeMinutes=0,
    )

    assert итог["perDay"] == 15, "потолок площадки не применился"
    assert итог["spanDays"] == 4
    assert any("не чаще" in п for п in итог["warnings"]), итог["warnings"]


# ── П6. Потолок прогрева ────────────────────────────────────────────────────


async def test_p6_warmup_ramp_caps_per_day(auth_client, monkeypatch):
    """Новый аккаунт на прогреве не получит больше своей ступени."""
    monkeypatch.setattr(settings, "warmup_ramp", "3,5,7")
    account = await make_account(auth_client, "p6")
    ролики = await _пачка(auth_client, 12)

    # Аккаунт создаётся в статусе warming_up, первый день — ступень 3.
    итог = await _план(
        auth_client, accountId=account, videoIds=ролики,
        startAt=datetime.now(UTC).replace(microsecond=0).isoformat(),
        mode="interval", perDay=10, randomizeMinutes=0,
    )

    assert итог["perDay"] == 3, "ступень прогрева не применилась"
    assert any("прогрев" in п.lower() for п in итог["warnings"]), итог["warnings"]


# ── П7. Рандомизация ────────────────────────────────────────────────────────


async def test_p7_randomization_keeps_the_gap(auth_client):
    """Времена не ровные, но минимальный промежуток не нарушен."""
    account = await make_account(auth_client, "p7")
    ролики = await _пачка(auth_client, 8)

    итог = await _план(
        auth_client, accountId=account, videoIds=ролики, startAt=START,
        mode="interval", everyHours=1, randomizeMinutes=10,
    )

    времена = _времена(итог)
    промежуток = timedelta(minutes=settings.posts_min_gap_minutes)
    for а, б in zip(времена, времена[1:]):
        assert б - а >= промежуток, f"{а} и {б} ближе допустимого"
    # Хоть одно время должно быть не ровно в :00 — иначе разброс не работает.
    assert any(м.minute != 0 or м.second != 0 for м in времена)


# ── П8. Превью ничего не создаёт ────────────────────────────────────────────


async def test_p8_dry_run_creates_nothing(auth_client):
    """Превью не пишет в posts; подтверждение — пишет."""
    account = await make_account(auth_client, "p8")
    ролики = await _пачка(auth_client, 5)
    было = await _постов()

    итог = await _план(
        auth_client, accountId=account, videoIds=ролики, startAt=START,
        mode="interval", everyHours=2,
    )
    assert итог["dryRun"] is True and итог["batchId"] is None
    assert await _постов() == было, "превью создало публикации"

    ответ = await auth_client.post(
        "/posts/schedule/plan",
        json={
            "accountId": account, "videoIds": ролики, "startAt": START,
            "mode": "interval", "everyHours": 2, "dryRun": False,
        },
    )
    assert ответ.status_code == 200, ответ.text
    подтверждено = ответ.json()
    assert подтверждено["created"] == 5
    assert подтверждено["batchId"]
    assert await _постов() == было + 5


async def test_batch_hashtags_follow_each_video_caption_without_leaking_to_next_batch(auth_client):
    account = await make_account(auth_client, "batch_tags")
    videos = await _пачка(auth_client, 2)
    for video_id, caption in zip(videos, ("Первая часть #mrbeast", "Вторая часть")):
        response = await auth_client.patch(f"/projects/{video_id}", json={"caption": caption})
        assert response.status_code == 200, response.text

    request = {"accountId": account, "videoIds": videos, "startAt": START,
               "mode": "interval", "everyHours": 2,
               "hashtags": ["#mrbeast", "shorts", "#MRBEAST"]}
    preview = await _план(auth_client, **request)
    captions = [item["caption"] for item in preview["items"]]
    assert captions[0].startswith("Первая часть #mrbeast")
    assert captions[1].startswith("Вторая часть")
    assert all(caption.lower().count("#mrbeast") == 1 for caption in captions)
    assert all(caption.endswith("#shorts") for caption in captions)

    created = await auth_client.post("/posts/schedule/plan", json={**request, "dryRun": False})
    assert created.status_code == 200, created.text
    async with SessionMaker() as session:
        posts = (await session.scalars(select(Post).where(
            Post.batch_id == pytest.importorskip("uuid").UUID(created.json()["batchId"])
        ).order_by(Post.scheduled_time))).all()
    assert [post.caption for post in posts] == captions

    next_batch = await _план(auth_client, **{**request, "hashtags": ["#animation"]})
    assert all("#animation" in item["caption"] for item in next_batch["items"])
    assert "#mrbeast" not in next_batch["items"][1]["caption"].lower()


# ── П9. Честная рекомендация слотов ─────────────────────────────────────────


async def test_p9_default_slots_are_marked_as_general(auth_client):
    """Свои слоты не заданы — предложены общие, и это сказано прямо."""
    account = await make_account(auth_client, "p9")
    ролики = await _пачка(auth_client, 3)

    итог = await _план(
        auth_client, accountId=account, videoIds=ролики, startAt=START,
        mode="interval", perDay=3,
    )

    assert итог["slotsAreDefault"] is True
    assert итог["slots"], "слоты не предложены"
    assert "не подобранные" in итог["slotsNote"], итог["slotsNote"]

    свои = await _план(
        auth_client, accountId=account, videoIds=ролики, startAt=START,
        mode="slots", slots=["09:00", "13:00", "18:00"],
    )
    assert свои["slotsAreDefault"] is False
    assert свои["slotsNote"] == ""


# ── П10. Независимость публикаций ───────────────────────────────────────────


async def test_p10_one_failed_post_does_not_touch_others(auth_client):
    """Сбой одной публикации не трогает остальные из пачки."""
    account = await make_account(auth_client, "p10")
    ролики = await _пачка(auth_client, 4)

    ответ = await auth_client.post(
        "/posts/schedule/plan",
        json={
            "accountId": account, "videoIds": ролики, "startAt": START,
            "mode": "interval", "everyHours": 2, "dryRun": False,
        },
    )
    пачка = ответ.json()["batchId"]

    async with SessionMaker() as session:
        посты = list(
            await session.scalars(select(Post).where(Post.batch_id == pytest.importorskip("uuid").UUID(пачка)))
        )
        посты[0].status = PostStatus.failed
        посты[0].error_message = "проверка независимости"
        await session.commit()

        остальные = list(
            await session.scalars(
                select(Post).where(
                    Post.batch_id == pytest.importorskip("uuid").UUID(пачка),
                    Post.status == PostStatus.scheduled,
                )
            )
        )
    assert len(остальные) == 3, "сбой одной публикации задел соседние"


# ── П11. Границы ────────────────────────────────────────────────────────────


async def test_p11_empty_batch_is_rejected(auth_client):
    """Пустая пачка — внятный отказ, а не падение."""
    account = await make_account(auth_client, "p11a")
    ответ = await auth_client.post(
        "/posts/schedule/plan",
        json={"accountId": account, "videoIds": [], "startAt": START, "mode": "interval"},
    )
    assert ответ.status_code == 422, ответ.text


async def test_p11_start_in_the_past_is_shifted(auth_client):
    """Старт в прошлом сдвигается вперёд, а не публикуется задним числом."""
    account = await make_account(auth_client, "p11b")
    ролики = await _пачка(auth_client, 2)

    итог = await _план(
        auth_client, accountId=account, videoIds=ролики,
        startAt="2020-01-01T10:00:00+00:00", mode="interval", everyHours=2,
    )

    времена = _времена(итог)
    assert времена[0] > datetime.now(UTC), "первая публикация осталась в прошлом"
    assert any("прошлом" in п for п in итог["warnings"]), итог["warnings"]


async def test_p11_single_video(auth_client):
    """Один ролик — одна публикация, без деления на ноль."""
    account = await make_account(auth_client, "p11c")
    ролики = await _пачка(auth_client, 1)

    итог = await _план(
        auth_client, accountId=account, videoIds=ролики, startAt=START,
        mode="interval", randomizeMinutes=0,
    )

    assert len(итог["items"]) == 1
    assert итог["spanDays"] == 1
    assert _времена(итог)[0] == datetime.fromisoformat(START)


async def test_p11_slots_mode_without_slots_is_rejected(auth_client):
    """Режим слотов без слотов — внятный отказ."""
    account = await make_account(auth_client, "p11d")
    ролики = await _пачка(auth_client, 3)

    ответ = await auth_client.post(
        "/posts/schedule/plan",
        json={
            "accountId": account, "videoIds": ролики, "startAt": START,
            "mode": "slots", "slots": [],
        },
    )
    assert ответ.status_code == 422, ответ.text
    assert "слот" in ответ.json()["detail"].lower()


async def test_p11_more_videos_than_span_allows(auth_client):
    """Роликов больше, чем влезает: пересчёт с предупреждением, не падение."""
    monkeypatch_gap = settings.posts_min_gap_minutes
    account = await make_account(auth_client, "p11e")
    ролики = await _пачка(auth_client, 30)

    итог = await _план(
        auth_client, accountId=account, videoIds=ролики, startAt=START,
        mode="interval", spanDays=1, randomizeMinutes=0,
    )

    # 30 за один день при часовом промежутке невозможно — потолок применился.
    assert итог["perDay"] <= (24 * 60) // monkeypatch_gap
    assert итог["spanDays"] >= 2
    assert итог["warnings"], "пересчёт прошёл молча"


# ── П12. Регрессия одиночной постановки ─────────────────────────────────────


async def test_p12_single_scheduling_still_works(auth_client):
    """Прежняя ручка одиночной публикации не задета."""
    account = await make_account(auth_client, "p12")
    проект = await make_ready_project(auth_client)

    ответ = await auth_client.post(
        "/posts/schedule",
        json={
            "projectId": проект, "accountId": account,
            "scheduledTime": START,
        },
    )
    assert ответ.status_code == 201, ответ.text
    assert ответ.json()["status"] == "scheduled"


async def test_batch_can_be_cancelled(auth_client):
    """Пачка отменяется разом — ради этого batch_id и заводился."""
    account = await make_account(auth_client, "pcancel")
    ролики = await _пачка(auth_client, 4)

    ответ = await auth_client.post(
        "/posts/schedule/plan",
        json={
            "accountId": account, "videoIds": ролики, "startAt": START,
            "mode": "interval", "everyHours": 2, "dryRun": False,
        },
    )
    пачка = ответ.json()["batchId"]

    снятие = await auth_client.delete(f"/posts/batch/{пачка}")
    assert снятие.status_code == 200, снятие.text
    assert снятие.json()["cancelled"] == 4

    async with SessionMaker() as session:
        осталось = await session.scalar(
            select(func.count()).select_from(Post).where(Post.status == PostStatus.scheduled)
        )
    assert осталось == 0
