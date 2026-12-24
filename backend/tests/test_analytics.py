"""Аналитика и уведомления."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.db.base import SessionMaker
from app.db.models import Account, AccountStatus, Post, PostStatus
from app.services import tasks
from tests.test_posts import make_account, make_ready_project
from tests.test_projects import create_project


async def test_overview_counts_accounts_and_projects(auth_client):
    await create_project(auth_client)
    await tasks.wait_idle(timeout=10)
    account_id = await make_account(auth_client)
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.status = AccountStatus.active
        await session.commit()

    response = await auth_client.get("/analytics/overview", params={"days": 7})

    assert response.status_code == 200
    body = response.json()
    assert body["accountsActive"] == 1
    assert body["projectsTotal"] == 1
    assert body["postsInPeriod"] == 0
    assert body["activity"] == {"active": 1, "inactive": 0, "error": 0}


async def test_overview_counts_published_views(auth_client):
    project_id = await make_ready_project(auth_client)
    account_id = await make_account(auth_client)
    now = datetime.now(UTC)
    async with SessionMaker() as session:
        session.add(
            Post(
                account_id=UUID(account_id),
                video_id=int(project_id),
                caption="Опубликовано",
                scheduled_time=now - timedelta(days=1),
                actual_time=now - timedelta(days=1),
                status=PostStatus.published,
                stats_json={"views": 1200, "likes": 90, "comments": 12, "shares": 4},
            )
        )
        await session.commit()

    overview = (await auth_client.get("/analytics/overview", params={"days": 7})).json()
    summary = (await auth_client.get("/analytics/summary", params={"days": 7})).json()

    assert overview["postsInPeriod"] == 1
    assert overview["viewsInPeriod"] == 1200
    assert summary["views"]["value"] == 1200
    assert summary["likes"]["value"] == 90
    assert len(summary["series"]) == 7
    assert sum(point["views"] for point in summary["series"]) == 1200
    assert summary["topAccounts"][0]["accountId"] == account_id


async def test_summary_filters_by_account(auth_client):
    project_id = await make_ready_project(auth_client)
    first = await make_account(auth_client, "history_bot")
    second = await make_account(auth_client, "facts_bot")
    now = datetime.now(UTC)

    async with SessionMaker() as session:
        for account_id, views in ((first, 500), (second, 700)):
            session.add(
                Post(
                    account_id=UUID(account_id),
                    video_id=int(project_id),
                    caption="Опубликовано",
                    scheduled_time=now - timedelta(hours=2),
                    actual_time=now - timedelta(hours=2),
                    status=PostStatus.published,
                    stats_json={"views": views},
                )
            )
        await session.commit()

    everything = (await auth_client.get("/analytics/summary", params={"days": 7})).json()
    only_second = (
        await auth_client.get("/analytics/summary", params={"days": 7, "account": second})
    ).json()

    assert everything["views"]["value"] == 1200
    assert only_second["views"]["value"] == 700


async def test_notifications_from_processing(auth_client):
    """Готовый монтаж сам кладёт уведомление в ленту."""
    await create_project(auth_client)
    await tasks.wait_idle(timeout=10)

    items = (await auth_client.get("/notifications")).json()

    assert len(items) == 1
    assert items[0]["kind"] == "success"
    assert items[0]["read"] is False

    assert (await auth_client.post(f"/notifications/{items[0]['id']}/read")).status_code == 204
    assert (await auth_client.get("/notifications")).json()[0]["read"] is True


async def test_mark_all_notifications_read(auth_client):
    await create_project(auth_client, name="Первый")
    await create_project(auth_client, name="Второй")
    await tasks.wait_idle(timeout=10)

    assert (await auth_client.post("/notifications/read-all")).status_code == 204

    items = (await auth_client.get("/notifications")).json()
    assert len(items) == 2
    assert all(item["read"] for item in items)
