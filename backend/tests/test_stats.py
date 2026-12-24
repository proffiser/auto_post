"""Сбор метрик публикаций (ТЗ 4.1) — то, чем питаются аналитика и детект
теневого бана."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import Account, AccountStatus, Platform, Post, PostMetricSnapshot, PostStatus, PublishVia
from app.services import stats, tasks
from app.services.publisher import ErrorKind, PublishError
from app.services.stats import match_tiktok_items, merge_stats
from app.services.tiktok_publisher import parse_studio_item
from tests.test_posts import make_account, make_ready_project


@pytest.fixture(autouse=True)
def monitoring_enabled(monkeypatch):
    monkeypatch.setattr(settings, "monitoring_enabled", True)


def collector_returning(values: dict[str, dict]):
    async def fake(account, urls):
        fake.calls.append(list(urls))
        return {url: values[url] for url in urls if url in values}, {"cookies": []}

    fake.calls = []
    return fake


async def make_published(client, account_id: str, count: int = 2, days_ago: int = 1) -> list[str]:
    project_id = await make_ready_project(client)
    now = datetime.now(UTC)
    urls: list[str] = []
    async with SessionMaker() as session:
        for index in range(count):
            url = f"https://www.instagram.com/reel/S{index}/"
            urls.append(url)
            session.add(
                Post(
                    account_id=UUID(account_id),
                    video_id=int(project_id),
                    caption="Опубликовано",
                    scheduled_time=now - timedelta(days=days_ago),
                    actual_time=now - timedelta(days=days_ago),
                    status=PostStatus.published,
                    post_url=url,
                    stats_json={"views": 0, "likes": 0, "comments": 0, "shares": 0},
                )
            )
        await session.commit()
    return urls


async def activate(account_id: str) -> None:
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.status = AccountStatus.active
        await session.commit()


async def test_metrics_are_written_to_posts(auth_client, monkeypatch):
    account_id = await make_account(auth_client)
    await activate(account_id)
    urls = await make_published(auth_client, account_id, count=2)
    collector = collector_returning(
        {
            urls[0]: {"views": 8420, "likes": 512, "comments": 37},
            urls[1]: {"views": 1200, "likes": 90, "comments": 4},
        }
    )
    monkeypatch.setattr(stats, "collect_stats", collector)

    await stats.collect_account_stats(account_id)

    async with SessionMaker() as session:
        posts = list(await session.scalars(select(Post).order_by(Post.id)))

    assert posts[0].stats_json["views"] == 8420
    assert posts[1].stats_json["likes"] == 90
    async with SessionMaker() as session:
        snapshots = list(await session.scalars(select(PostMetricSnapshot).order_by(PostMetricSnapshot.post_id)))
    assert len(snapshots) == 2
    assert snapshots[0].views == 8420
    assert snapshots[0].shares is None
    # Один вход в браузер на аккаунт, а не на ссылку.
    assert len(collector.calls) == 1


async def test_vmos_tiktok_uses_public_video_metrics_without_browser(auth_client, monkeypatch):
    account_id = await make_account(auth_client)
    await activate(account_id)
    await make_published(auth_client, account_id, count=1)
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.platform = Platform.tiktok
        account.publish_via = PublishVia.vmos
        post = await session.scalar(select(Post))
        post.platform = Platform.tiktok
        post.post_url = "https://www.tiktok.com/@gamerushclips11/video/7699108608864292127"
        await session.commit()

    monkeypatch.setattr(stats.tiktok_publisher, "public_video_stats",
                        lambda *_: {"views": 192, "likes": 4, "comments": 2, "shares": 1})

    async def unexpected_browser(*_):
        raise AssertionError("VMOS metrics must not open TikTok Studio")

    monkeypatch.setattr(stats, "_через_tiktok_studio", unexpected_browser)
    await stats.collect_account_stats(account_id)
    async with SessionMaker() as session:
        post = await session.scalar(select(Post))
        assert {key: post.stats_json[key] for key in ("views", "likes", "comments", "shares")} == {
            "views": 192, "likes": 4, "comments": 2, "shares": 1,
        }
        assert datetime.fromisoformat(post.stats_json["collected_at"]).tzinfo is not None


async def test_vmos_instagram_uses_phone_without_browser_session(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "stats_phone_fallback_enabled", True)
    from unittest.mock import AsyncMock
    account_id = await make_account(auth_client)
    await activate(account_id)
    await make_published(auth_client, account_id, count=1)
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.platform = Platform.instagram; account.publish_via = PublishVia.vmos
        account.vmos_pad_code = "PAD"; account.session_data = None
        post = await session.scalar(select(Post)); pid = post.id
        post.stats_json = {"likes": 4, "publication_confirmation": {"state": "verified_phone"}}
        await session.commit()
    phone = AsyncMock(return_value={pid: {"views": 189}})
    browser = AsyncMock(side_effect=AssertionError("A phone account must not require browser login"))
    monkeypatch.setattr(stats, "collect_instagram_phone_metrics", phone)
    monkeypatch.setattr(stats, "collect_stats", browser)
    await stats.collect_account_stats(account_id)
    async with SessionMaker() as session:
        post = await session.get(Post, pid)
        assert post.stats_json["views"] == 189 and post.stats_json["likes"] == 4
        assert post.stats_json["publication_confirmation"]["state"] == "verified_phone"
        snapshot = await session.scalar(select(PostMetricSnapshot).where(PostMetricSnapshot.post_id == pid))
        assert snapshot.views == 189 and snapshot.likes is None
    phone.assert_awaited_once(); browser.assert_not_awaited()


async def test_unavailable_public_metrics_fall_back_to_exact_phone_observation(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "stats_phone_fallback_enabled", True)
    from unittest.mock import AsyncMock
    from app.db.models import PostMetricSnapshot
    account_id = await make_account(auth_client)
    await activate(account_id)
    await make_published(auth_client, account_id, count=1)
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.platform = Platform.tiktok;account.publish_via = PublishVia.vmos
        post = await session.scalar(select(Post));pid = post.id
        post.platform = Platform.tiktok
        post.post_url = "https://www.tiktok.com/@gamerushclips11/video/7699108608864292127"
        post.external_ref = "vmos:123"
        post.stats_json = {"likes": 4, "publication_confirmation": {"state": "verified_phone"}}
        await session.commit()
    monkeypatch.setattr(stats.tiktok_publisher, "public_video_stats", lambda *_: None)
    phone = AsyncMock(return_value={pid: {"views": 42}})
    monkeypatch.setattr(stats, "collect_phone_metrics", phone)
    await stats.collect_account_stats(account_id)
    async with SessionMaker() as session:
        post = await session.get(Post, pid)
        assert post.stats_json["views"] == 42 and post.stats_json["likes"] == 4
        assert post.stats_json["publication_confirmation"]["state"] == "verified_phone"
        assert post.stats_json["metrics_source"] == "phone" and post.external_ref == "vmos:123"
        snapshots = list(await session.scalars(select(PostMetricSnapshot).where(PostMetricSnapshot.post_id == pid)))
        assert len(snapshots) == 1 and snapshots[0].views == 42 and snapshots[0].likes is None
    phone.assert_awaited_once()


async def test_unreadable_metric_keeps_previous_value(auth_client, monkeypatch):
    """Сменилась вёрстка — счётчик не нашли. Затирать нулём нельзя."""
    account_id = await make_account(auth_client)
    await activate(account_id)
    urls = await make_published(auth_client, account_id, count=1)
    async with SessionMaker() as session:
        post = await session.scalar(select(Post))
        post.stats_json = {"views": 5000, "likes": 300, "comments": 20, "shares": 0}
        await session.commit()

    monkeypatch.setattr(
        stats,
        "collect_stats",
        collector_returning({urls[0]: {"views": None, "likes": 350, "comments": None}}),
    )

    await stats.collect_account_stats(account_id)

    async with SessionMaker() as session:
        post = await session.scalar(select(Post))

    assert post.stats_json["views"] == 5000
    assert post.stats_json["likes"] == 350
    async with SessionMaker() as session:
        snapshot = await session.scalar(select(PostMetricSnapshot))
        assert snapshot.views is None
        assert snapshot.likes == 350


async def test_old_posts_are_skipped(auth_client, monkeypatch):
    account_id = await make_account(auth_client)
    await activate(account_id)
    await make_published(auth_client, account_id, count=1, days_ago=settings.stats_window_days + 5)
    collector = collector_returning({})
    monkeypatch.setattr(stats, "collect_stats", collector)

    await stats.collect_account_stats(account_id)

    assert collector.calls == []


async def test_failure_is_logged_without_touching_account(auth_client, monkeypatch):
    account_id = await make_account(auth_client)
    await activate(account_id)
    await make_published(auth_client, account_id, count=1)

    async def failing(account, urls):
        raise PublishError(ErrorKind.timeout, "не открылось")

    monkeypatch.setattr(stats, "collect_stats", failing)

    await stats.collect_account_stats(account_id)

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        post = await session.scalar(select(Post))

    # Сбор метрик — дело второстепенное: статус аккаунта меняет только проверка.
    assert account.status is AccountStatus.active
    assert post.stats_json["views"] == 0


async def test_job_enqueues_accounts_with_fresh_posts(auth_client, monkeypatch):
    account_id = await make_account(auth_client)
    await activate(account_id)
    urls = await make_published(auth_client, account_id, count=1)
    collector = collector_returning({urls[0]: {"views": 777, "likes": 7, "comments": 1}})
    monkeypatch.setattr(stats, "collect_stats", collector)

    await stats.collect_all_stats()
    await tasks.wait_idle(timeout=10)

    async with SessionMaker() as session:
        post = await session.scalar(select(Post))

    assert post.stats_json["views"] == 777


async def test_job_does_nothing_while_monitoring_is_off(auth_client, monkeypatch):
    account_id = await make_account(auth_client)
    await activate(account_id)
    await make_published(auth_client, account_id, count=1)
    collector = collector_returning({})
    monkeypatch.setattr(stats, "collect_stats", collector)
    monkeypatch.setattr(settings, "monitoring_enabled", False)

    await stats.collect_all_stats()
    await tasks.wait_idle(timeout=5)

    assert collector.calls == []


@pytest.mark.parametrize(
    ("current", "fresh", "expected"),
    [
        (None, {"views": 10}, {"views": 10, "likes": 0, "comments": 0, "shares": 0}),
        ({"views": 5, "likes": 1}, {"views": None}, {"views": 5, "likes": 1}),
        ({"views": 5}, {"views": 9, "likes": 2}, {"views": 9, "likes": 2}),
    ],
)
def test_merge_stats(current, fresh, expected):
    merged = merge_stats(current, fresh)
    assert {key: value for key, value in merged.items() if key not in {"collected_at","metric_collected_at"}} == expected
    for key,value in fresh.items():
        if value is not None:assert key in merged['metric_collected_at']
    if any(value is not None for value in fresh.values()):
        assert datetime.fromisoformat(merged["collected_at"]).tzinfo is not None
    else:
        assert "collected_at" not in merged


async def test_tiktok_studio_collects_without_post_url_for_paused_account(auth_client, monkeypatch):
    """Именно такой случай был на проде: Studio доступна, профиль и URL — нет."""
    project_id = await make_ready_project(auth_client)
    account_id = await make_account(auth_client, "tt_stats")
    posted_at = datetime.now(UTC) - timedelta(days=1)
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.platform = Platform.tiktok
        account.status = AccountStatus.paused
        session.add(
            Post(
                account_id=account.id,
                video_id=int(project_id),
                platform=Platform.tiktok,
                caption="",
                post_url=None,
                scheduled_time=posted_at,
                actual_time=posted_at,
                status=PostStatus.published,
            )
        )
        await session.commit()

    calls: list[str] = []

    async def collect_tiktok(creds):
        calls.append(creds.login)
        return ([{
            "item_id": "7491234567890123456", "post_time": int(posted_at.timestamp()) - 60,
            "views": 1234, "likes": 56, "comments": 7, "shares": 8,
        }], {"cookies": []})

    async def collect_instagram(creds, urls):
        pytest.fail("TikTok must not use the Instagram collector")

    monkeypatch.setattr(stats.tiktok_publisher, "collect_studio_stats", collect_tiktok)
    monkeypatch.setattr(stats, "collect_stats", collect_instagram)

    await stats.collect_all_stats()
    await tasks.wait_idle(timeout=10)

    async with SessionMaker() as session:
        post = await session.scalar(select(Post))
        account = await session.get(Account, UUID(account_id))
    assert calls == ["tt_stats"]
    assert {key: post.stats_json[key] for key in ("views", "likes", "comments", "shares")} == {
        "views": 1234, "likes": 56, "comments": 7, "shares": 8,
    }
    assert datetime.fromisoformat(post.stats_json["collected_at"]).tzinfo is not None
    assert post.external_ref == "7491234567890123456"
    assert post.post_url is None
    assert account.status is AccountStatus.paused


def test_tiktok_time_match_requires_unambiguous_item():
    from types import SimpleNamespace

    posted_at = datetime.now(UTC)
    post = SimpleNamespace(id=1, actual_time=posted_at, external_ref=None, post_url=None)
    items = [
        {"item_id": "111", "post_time": int(posted_at.timestamp()) - 60},
        {"item_id": "222", "post_time": int(posted_at.timestamp()) + 60},
    ]
    assert match_tiktok_items([post], items) == {}
    post.external_ref = "222"
    assert match_tiktok_items([post], items) == {1: items[1]}
    post.external_ref = "333"
    assert match_tiktok_items([post], items[:1]) == {}


def test_tiktok_studio_item_parser_rejects_incomplete_metrics():
    raw = {
        "item_id": "7491234567890123456", "post_time": "1780000000",
        "play_count": 100, "like_count": 10, "comment_count": 2, "share_count": 1,
    }
    assert parse_studio_item(raw)["views"] == 100
    assert parse_studio_item({**raw, "comment_count": None}) is None


def test_stats_read_uses_the_saved_session():
    """Чтение метрик идёт по сессии, а не входом по паролю.

    Сбор раз в три часа с входом паролем — это регулярный стук в страницу
    входа с того же адреса, с которого мы публикуем.
    """
    import inspect

    from app.services.publisher import collect_stats_sync

    исходник = inspect.getsource(collect_stats_sync)
    assert "resume_session()" in исходник
    assert "publisher.login()" not in исходник
