from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select

from app.db.base import SessionMaker
from app.db.models import Post, PostStatus
from tests.test_posts import make_account
from tests.test_stats import make_published


async def test_published_feed_uses_actual_time_and_exposes_zero_observation(auth_client):
    aid = await make_account(auth_client)
    await make_published(auth_client, aid, count=2)
    now = datetime.now(UTC)
    async with SessionMaker() as s:
        older, latest = list(await s.scalars(select(Post).where(Post.account_id == UUID(aid)).order_by(Post.id)))
        older.actual_time = now-timedelta(hours=2); older.scheduled_time = now-timedelta(minutes=1)
        latest.actual_time = now-timedelta(minutes=2); latest.scheduled_time = now-timedelta(hours=3)
        latest.stats_json = {"views": 0, "collected_at": now.isoformat()}
        latest_id, older_id = str(latest.id), str(older.id)
        await s.commit()
    response = await auth_client.get('/posts?status=published&sort_by=published&per_page=3')
    assert response.status_code == 200
    rows = response.json()['items']
    assert [p['id'] for p in rows] == [latest_id, older_id]
    assert rows[0]['stats']['views'] == 0 and rows[0]['statsCollectedAt'] is not None
    assert rows[1]['statsCollectedAt'] is None
    default = (await auth_client.get('/posts?status=published')).json()['items']
    assert [p['id'] for p in default] == [older_id, latest_id]
