"""Account classification and saved views remain independent and user-scoped."""

import pytest
from datetime import UTC, datetime, timedelta
from uuid import UUID
from httpx import ASGITransport, AsyncClient

from app.db.base import SessionMaker
from app.db.models import Post, PostStatus
from app.main import app
from tests.test_posts import make_ready_project


async def _account(client, name: str):
    response = await client.post("/accounts", json={
        "username": name, "password": "test-password", "platform": "instagram",
    })
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.mark.asyncio
async def test_account_classification_merges_without_replacing_other_dimensions(auth_client):
    account_id = await _account(auth_client, "classify_one")
    first = await auth_client.patch(f"/accounts/{account_id}", json={
        "classification": {"geoCountry": "US", "theme": "Gaming", "tags": ["fresh"]},
    })
    assert first.status_code == 200, first.text
    second = await auth_client.patch(f"/accounts/{account_id}", json={
        "classification": {"campaign": "MW4"},
    })
    assert second.status_code == 200, second.text
    fields = second.json()["classification"]
    assert (fields["geoCountry"], fields["theme"], fields["campaign"], fields["tags"]) == (
        "US", "Gaming", "MW4", ["fresh"],
    )
    assert (await auth_client.get("/accounts")).json()["items"][0]["classification"] == fields
    activity = await auth_client.get("/account-workspace/activity")
    assert activity.status_code == 200, activity.text
    assert activity.json() == {}
    await auth_client.patch(f"/accounts/{account_id}", json={
        "classification": {"externalIp": "1.2.3.4", "proxyId": "old-proxy"},
    })
    changed_proxy = await auth_client.patch(f"/accounts/{account_id}", json={
        "proxy": "http://user:secret@5.6.7.8:8000",
    })
    assert changed_proxy.status_code == 200, changed_proxy.text
    assert changed_proxy.json()["classification"]["externalIp"] is None
    assert changed_proxy.json()["classification"]["proxyId"] is None


@pytest.mark.asyncio
async def test_account_activity_aggregates_only_collected_published_metrics(auth_client):
    account_id = await _account(auth_client, "stats_account")
    video_id = int(await make_ready_project(auth_client))
    now = datetime.now(UTC)
    async with SessionMaker() as session:
        for offset, stats in (
            (2, {"views": 120, "likes": 9, "comments": 2, "shares": 1}),
            (1, {"views": 0, "likes": 0, "comments": 0, "shares": 0,
                 "collected_at": now.isoformat()}),
            (0, {"views": 0, "likes": 0, "comments": 0, "shares": 0}),
        ):
            posted_at = now - timedelta(days=offset)
            session.add(Post(account_id=UUID(account_id), video_id=video_id,
                             scheduled_time=posted_at, actual_time=posted_at,
                             status=PostStatus.published, stats_json=stats))
        await session.commit()

    response = await auth_client.get("/account-workspace/activity")
    assert response.status_code == 200, response.text
    item = response.json()[account_id]
    assert item["postCount"] == 3
    assert item["measuredPostCount"] == 2
    assert (item["views"], item["likes"], item["comments"], item["shares"]) == (120, 9, 2, 1)
    assert item["lastPostViews"] is None
    assert item["metricsUpdatedAt"] == now.isoformat()


@pytest.mark.asyncio
async def test_saved_view_and_experiment_membership(auth_client):
    first = await _account(auth_client, "experiment_a")
    second = await _account(auth_client, "experiment_b")
    view = await auth_client.post("/account-workspace/views", json={
        "name": "US Gaming", "filters": {"geoCountry": "US", "theme": "Gaming"},
    })
    assert view.status_code == 201, view.text
    view_id = view.json()["id"]
    assert (await auth_client.get("/account-workspace/views")).json()[0]["filters"]["theme"] == "Gaming"
    renamed = await auth_client.put(f"/account-workspace/views/{view_id}", json={
        "name": "US Gaming · MW4", "filters": {"campaign": "MW4"},
    })
    assert renamed.json()["name"] == "US Gaming · MW4"

    created = await auth_client.post("/account-workspace/experiments", json={
        "name": "TEST_WEB_VS_ANDROID", "status": "running",
    })
    assert created.status_code == 201, created.text
    experiment_id = created.json()["id"]
    added = await auth_client.post(f"/account-workspace/experiments/{experiment_id}/members", json={
        "accountIds": [first, second], "arm": "A",
    })
    assert added.status_code == 200, added.text
    assert len(added.json()["members"]) == 2
    moved = await auth_client.post(f"/account-workspace/experiments/{experiment_id}/members", json={
        "accountIds": [second], "arm": "B",
    })
    assert {row["accountId"]: row["arm"] for row in moved.json()["members"]} == {first: "A", second: "B"}
    assert len((await auth_client.get("/account-workspace/experiments")).json()) == 1


@pytest.mark.asyncio
async def test_proxy_history_exposes_host_without_credentials(auth_client):
    response = await auth_client.post("/accounts", json={
        "username": "proxy_history_one", "password": "test-password", "platform": "instagram",
        "proxy": "http://user:secret@1.2.3.4:8000",
    })
    assert response.status_code == 201, response.text
    history = await auth_client.get("/account-workspace/proxy-history?host=1.2.3.4")
    assert history.status_code == 200, history.text
    assert history.json()[0]["accountId"] == response.json()["id"]
    assert "secret" not in history.text


@pytest.mark.asyncio
async def test_saved_views_and_experiments_are_user_scoped(auth_client):
    view = await auth_client.post("/account-workspace/views", json={"name": "Private", "filters": {}})
    experiment = await auth_client.post("/account-workspace/experiments", json={"name": "Private"})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test/api") as other:
        registered = await other.post("/auth/register", json={
            "name": "Another user", "email": "other@example.com", "password": "secret123",
        })
        assert registered.status_code == 201, registered.text
        assert (await other.get("/account-workspace/views")).json() == []
        assert (await other.get("/account-workspace/experiments")).json() == []
        assert (await other.put(f"/account-workspace/views/{view.json()['id']}", json={
            "name": "Changed", "filters": {},
        })).status_code == 404
        assert (await other.put(f"/account-workspace/experiments/{experiment.json()['id']}", json={
            "name": "Changed", "status": "running",
        })).status_code == 404
