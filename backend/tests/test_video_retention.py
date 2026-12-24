"""Files disappear only when publishing no longer needs them."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select

from app.db.base import SessionMaker
from app.db.models import Post, PostStatus, Video, VideoStatus
from app.services.storage import storage
from app.services import video_retention
from tests.test_posts import make_account, make_ready_project


async def test_source_is_removed_after_render_but_ready_video_stays_usable(auth_client):
    video_id = int(await make_ready_project(auth_client))
    async with SessionMaker() as session:
        video = await session.get(Video, video_id)
        source, processed = video.source_path, video.processed_path

    assert storage.exists(source) and storage.exists(processed)
    assert await video_retention.cleanup_ready_sources() == 1
    assert not storage.exists(source)
    assert storage.exists(processed)
    assert (await auth_client.get(f"/projects/{video_id}")).json()["sourceAvailable"] is False
    duplicate = await auth_client.post(f"/projects/{video_id}/duplicate")
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "SOURCE_FILE_REMOVED"


async def test_processed_file_waits_for_every_post_then_preserves_history(auth_client):
    video_id = int(await make_ready_project(auth_client))
    account_id = UUID(await make_account(auth_client))
    now = datetime.now(UTC)
    async with SessionMaker() as session:
        video = await session.get(Video, video_id)
        processed = video.processed_path
        session.add_all([
            Post(video_id=video_id, account_id=account_id, status=PostStatus.published,
                 post_url="https://example.com/post/1",
                 scheduled_time=now - timedelta(days=3), actual_time=now - timedelta(days=2)),
            Post(video_id=video_id, account_id=account_id, status=PostStatus.scheduled,
                 scheduled_time=now + timedelta(days=1)),
        ])
        await session.commit()

    assert await video_retention.cleanup_published_videos(now=now) == 0
    assert storage.exists(processed)
    async with SessionMaker() as session:
        posts = list(await session.scalars(select(Post).where(Post.video_id == video_id).order_by(Post.id)))
        posts[1].status = PostStatus.published
        posts[1].actual_time = now - timedelta(hours=1)
        await session.commit()
    assert await video_retention.cleanup_published_videos(now=now + timedelta(days=2)) == 0
    async with SessionMaker() as session:
        post = await session.scalar(select(Post).where(Post.video_id == video_id).order_by(Post.id.desc()))
        post.post_url = "https://example.com/post/2"
        await session.commit()
    assert await video_retention.cleanup_published_videos(now=now) == 0

    assert await video_retention.cleanup_published_videos(now=now + timedelta(days=2)) == 1
    assert not storage.exists(processed)
    async with SessionMaker() as session:
        video = await session.get(Video, video_id)
        posts = list(await session.scalars(select(Post).where(Post.video_id == video_id)))
    assert video.status is VideoStatus.archived
    assert video.processed_path is None
    assert len(posts) == 2 and all(post.status is PostStatus.published for post in posts)
    assert (await auth_client.get(f"/projects/{video_id}")).json()["status"] == "archived"
    listing = await auth_client.get("/projects", params={"per_page": 100})
    assert listing.status_code == 200
    archived_project = next(
        item for item in listing.json()["items"] if item["id"] == str(video_id)
    )
    assert archived_project["status"] == "archived"
    archived_listing = await auth_client.get("/projects", params={"status": "archived"})
    assert archived_listing.status_code == 200
    assert any(item["id"] == str(video_id) for item in archived_listing.json()["items"])
    response = await auth_client.post("/posts/schedule", json={
        "projectId": str(video_id), "accountId": str(account_id),
        "scheduledTime": (now + timedelta(days=3)).isoformat(),
    })
    assert response.status_code == 409
    assert response.json()["code"] == "VIDEO_ARCHIVED"
