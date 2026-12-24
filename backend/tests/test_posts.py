"""Планирование и публикации (ТЗ 1.3 /posts/*)."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from sqlalchemy import select

from app.db.base import SessionMaker
from app.api.routes.posts import _caption_for_account
from app.core.errors import Invalid
from app.db.models import Account, Platform, Post, PostStatus, PublishVia, VmosTask
from app.services import tasks
from app.services.posting import scan_due_posts
from tests.test_projects import create_project


def test_vmos_schedule_rejects_more_than_five_final_hashtags() -> None:
    video = SimpleNamespace(name="LVLUP", structure_json={
        "requiredHashtags": ["игры", "gta6", "GTA", "shorts", "gta6leaks",
                             "нарезка", "новостиигр", "games", "cs2", "roblox"],
    })
    account = SimpleNamespace(login="level.up146", platform=Platform.tiktok,
                              publish_via=PublishVia.vmos)
    with pytest.raises(Invalid, match="не более 5 хэштегов"):
        _caption_for_account(video, "Новости GTA", account)
    video.structure_json["requiredHashtags"] = video.structure_json["requiredHashtags"][:5]
    assert _caption_for_account(video, "Новости GTA", account).endswith(
        "#игры #gta6 #GTA #shorts #gta6leaks"
    )


async def make_account(client, username="history_bot"):
    response = await client.post(
        "/accounts",
        json={
            "username": username,
            "password": "ig-password",
            "groupTag": "История",
            "proxy": None,
            "totpSecret": None,
        },
    )
    return response.json()["id"]


async def make_ready_project(client):
    project_id = (await create_project(client)).json()["id"]
    await tasks.wait_idle(timeout=10)
    return project_id


async def test_instagram_mobile_confirmation_records_operator_source(auth_client):
    project_id = await make_ready_project(auth_client)
    account_id = await make_account(auth_client, "ig_mobile_confirm")
    created = await auth_client.post("/posts/schedule", json={
        "projectId": project_id, "accountId": account_id,
        "scheduledTime": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
    })
    assert created.status_code == 201
    post_id = int(created.json()["id"])
    async with SessionMaker() as session:
        post = await session.get(Post, post_id)
        account = await session.get(Account, post.account_id)
        account.platform = Platform.instagram
        account.publish_via = PublishVia.vmos
        post.status = PostStatus.pending_review
        post.external_ref = "vmos:991"
        session.add(VmosTask(id=991, account_id=account.id, post_id=post_id,
                             pad_code="PAD-IG", operation="publish_direct",
                             status="uncertain"))
        await session.commit()

    wrong = await auth_client.post(f"/posts/{post_id}/confirm-mobile", json={
        "post_url": "https://www.tiktok.com/@someone/video/1234567890123456789",
    })
    assert wrong.status_code == 422
    confirmed = await auth_client.post(f"/posts/{post_id}/confirm-mobile", json={
        "post_url": "https://www.instagram.com/reel/CyExample123/?igsh=abc",
    })
    assert confirmed.status_code == 200
    assert confirmed.json()["status"] == "published"
    assert confirmed.json()["postUrl"] == "https://www.instagram.com/reel/CyExample123/"
    async with SessionMaker() as session:
        task = await session.get(VmosTask, 991)
        assert task.status == "success"
        assert task.result_json["confirmation_source"] == "operator"


async def test_bulk_schedule_spreads_by_interval(auth_client):
    project_id = await make_ready_project(auth_client)
    first = await make_account(auth_client, "history_bot")
    second = await make_account(auth_client, "facts_bot")
    start = datetime.now(UTC) + timedelta(hours=1)

    response = await auth_client.post(
        "/posts/schedule/bulk",
        json={
            "projectId": project_id,
            "accountIds": [first, second],
            "startAt": start.isoformat(),
            "intervalMinutes": 30,
        },
    )

    assert response.status_code == 201
    created = response.json()
    assert len(created) == 2
    delta = datetime.fromisoformat(created[1]["scheduledTime"]) - datetime.fromisoformat(
        created[0]["scheduledTime"]
    )
    assert delta == timedelta(minutes=30)
    # Подпись собирается из проекта: текст плюс хештеги.
    assert created[0]["caption"].endswith("#факты #интересное #reels")
    assert created[0]["status"] == "scheduled"


async def test_schedule_single_post(auth_client):
    project_id = await make_ready_project(auth_client)
    account_id = await make_account(auth_client)
    when = datetime.now(UTC) + timedelta(hours=2)

    response = await auth_client.post(
        "/posts/schedule",
        json={
            "projectId": project_id,
            "accountId": account_id,
            "scheduledTime": when.isoformat(),
            "caption": "Своя подпись",
        },
    )

    assert response.status_code == 201
    assert response.json()["caption"].startswith("Своя подпись")


async def test_bulk_schedule_rejects_foreign_account(auth_client, client):
    project_id = await make_ready_project(auth_client)
    account_id = await make_account(auth_client)
    await client.post("/auth/logout")
    await client.post(
        "/auth/register",
        json={"name": "Чужой", "email": "other@example.com", "password": "secret123"},
    )

    response = await client.post(
        "/posts/schedule/bulk",
        json={
            "projectId": project_id,
            "accountIds": [account_id],
            "startAt": datetime.now(UTC).isoformat(),
        },
    )

    assert response.status_code == 404


async def test_project_becomes_scheduled_in_list(auth_client):
    project_id = await make_ready_project(auth_client)
    account_id = await make_account(auth_client)
    await auth_client.post(
        "/posts/schedule",
        json={
            "projectId": project_id,
            "accountId": account_id,
            "scheduledTime": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        },
    )

    project = (await auth_client.get(f"/projects/{project_id}")).json()

    assert project["status"] == "scheduled"


async def test_list_filters_by_range_and_status(auth_client):
    project_id = await make_ready_project(auth_client)
    account_id = await make_account(auth_client)
    base = datetime.now(UTC) + timedelta(days=1)
    for offset in (0, 24, 48):
        await auth_client.post(
            "/posts/schedule",
            json={
                "projectId": project_id,
                "accountId": account_id,
                "scheduledTime": (base + timedelta(hours=offset)).isoformat(),
            },
        )

    window = await auth_client.get(
        "/posts",
        params={
            "from": base.isoformat(),
            "to": (base + timedelta(hours=30)).isoformat(),
            "order": "asc",
        },
    )

    assert window.json()["total"] == 2
    times = [p["scheduledTime"] for p in window.json()["items"]]
    assert times == sorted(times)

    published = await auth_client.get("/posts", params={"status": "published"})
    assert published.json()["total"] == 0


async def test_reschedule_and_cancel(auth_client):
    project_id = await make_ready_project(auth_client)
    account_id = await make_account(auth_client)
    created = (
        await auth_client.post(
            "/posts/schedule",
            json={
                "projectId": project_id,
                "accountId": account_id,
                "scheduledTime": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            },
        )
    ).json()
    moved_to = datetime.now(UTC) + timedelta(days=2)

    moved = await auth_client.patch(
        f"/posts/{created['id']}", json={"scheduledTime": moved_to.isoformat()}
    )
    assert moved.status_code == 200

    assert (await auth_client.delete(f"/posts/{created['id']}")).status_code == 204
    after = (await auth_client.get("/posts", params={"status": "cancelled"})).json()
    assert after["total"] == 1

    # Перенос отменённой публикации запрещён.
    again = await auth_client.patch(
        f"/posts/{created['id']}", json={"scheduledTime": moved_to.isoformat()}
    )
    assert again.status_code == 409
    assert again.json()["code"] == "NOT_SCHEDULED"


async def test_retry_returns_post_to_schedule(auth_client):
    project_id = await make_ready_project(auth_client)
    account_id = await make_account(auth_client)
    created = (
        await auth_client.post(
            "/posts/schedule",
            json={
                "projectId": project_id,
                "accountId": account_id,
                "scheduledTime": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            },
        )
    ).json()

    async with SessionMaker() as session:
        post = await session.get(Post, int(created["id"]))
        post.status = PostStatus.failed
        post.error_message = "Instagram не принял видео"
        await session.commit()

    response = await auth_client.post(f"/posts/{created['id']}/retry")

    assert response.status_code == 200
    assert response.json()["status"] == "scheduled"
    assert response.json()["errorMessage"] is None


async def test_scanner_does_not_touch_posts_while_posting_disabled(auth_client):
    """Фаза 3 ещё не написана: сканер не должен помечать публикации упавшими."""
    project_id = await make_ready_project(auth_client)
    account_id = await make_account(auth_client)
    created = (
        await auth_client.post(
            "/posts/schedule",
            json={
                "projectId": project_id,
                "accountId": account_id,
                "scheduledTime": (datetime.now(UTC) - timedelta(minutes=5)).isoformat(),
            },
        )
    ).json()

    await scan_due_posts()

    async with SessionMaker() as session:
        post = await session.scalar(select(Post).where(Post.id == int(created["id"])))

    assert post.status is PostStatus.scheduled
    assert post.attempts == 0
