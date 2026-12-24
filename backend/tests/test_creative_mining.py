from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from app.db.base import Base
from app.db.models import (Account, CreativeCandidate, CreativeDNA, CreativeMetricSnapshot, Post,
                           PostStatus, StudioMediaJob, StudioOutput, StudioOutputStatus,
                           StudioProject, Video)
from app.services.creative_mining import _score, record_metrics
from app.services.creative_mining_provider import (
    MiningProviderError, ReferenceMetadata, YouTubeProvider, tiktok_video_from_url, youtube_id_from_url,
)


async def test_thumbnail_proxy_uses_canonical_youtube_host(auth_client, monkeypatch):
    from types import SimpleNamespace
    from app.api.routes import creative_mining
    from app.db.base import SessionMaker

    added = await auth_client.post("/studio/mining/references", json={"url": "https://youtu.be/AbC_123-xyz"})
    assert added.status_code == 200
    identifier = added.json()["id"]
    async with SessionMaker() as session:
        row = await session.get(CreativeCandidate, __import__("uuid").UUID(identifier))
        row.thumbnail_url = "http://127.0.0.1/private"
        await session.commit()

    def respond(request):
        assert request.url.host == "i.ytimg.com"
        assert request.url.path == "/vi/AbC_123-xyz/hqdefault.jpg"
        return httpx.Response(200, content=b"image-data", headers={"content-type": "image/jpeg"})

    client_class = httpx.AsyncClient
    monkeypatch.setattr(creative_mining, "httpx", SimpleNamespace(
        AsyncClient=lambda **kwargs: client_class(transport=httpx.MockTransport(respond), **kwargs),
        HTTPError=httpx.HTTPError))
    image = await auth_client.get(f"/studio/mining/candidates/{identifier}/thumbnail")
    assert image.status_code == 200
    assert image.content == b"image-data"
    assert image.headers["cache-control"] == "private, max-age=3600"


@pytest.mark.real_ffmpeg
async def test_candidate_download_is_attached_to_unique_project_without_dna(auth_client, monkeypatch, tmp_path):
    import shutil
    import subprocess
    from uuid import UUID
    from app.api.routes import creative_mining
    from app.db.base import SessionMaker
    from app.db.models import ImportJob, MediaAsset, StudioProjectAsset
    from app.services import mining_download, studio_import
    from app.services.ffmpeg import ffmpeg_bin

    original = tmp_path / "original.mp4"
    subprocess.run([ffmpeg_bin(), "-nostdin", "-f", "lavfi", "-i", "color=c=blue:s=160x284:r=25:d=4",
                    "-c:v", "libx264", "-preset", "ultrafast", "-y", str(original)],
                   capture_output=True, check=True, timeout=30)
    requested = []

    def download(url, target, cancelled, on_progress):
        requested.append(url)
        shutil.copyfile(original, target)
        size = original.stat().st_size
        on_progress(size, size)
        return {"filename": "youtube-AbC_123-xyz.mp4", "family": "video", "bytesDownloaded": size,
                "bytesTotal": size, "host": "www.youtube.com", "contentType": "video/mp4"}

    async def no_enqueue(*_args, **_kwargs):
        return False

    monkeypatch.setattr(mining_download, "download_youtube", download)
    monkeypatch.setattr(creative_mining, "enqueue", no_enqueue)
    reference = (await auth_client.post("/studio/mining/references", json={"url": "https://youtu.be/AbC_123-xyz"})).json()
    route = f"/studio/mining/candidates/{reference['id']}/import"
    assert (await auth_client.get(route)).json() is None
    started = await auth_client.post(route)
    assert started.status_code == 202, started.text
    repeated = await auth_client.post(route)
    assert repeated.json()["id"] == started.json()["id"]
    await studio_import.run_import_job(started.json()["id"])
    ready = (await auth_client.get(route)).json()
    assert ready["status"] == "ready", ready
    assert ready["mediaAssetId"]
    assert requested == ["https://www.youtube.com/watch?v=AbC_123-xyz"]
    async with SessionMaker() as session:
        asset = await session.get(MediaAsset, UUID(ready["mediaAssetId"]))
        project = await session.get(StudioProject, UUID(ready["projectId"]))
        assert asset.metadata_json["miningReferenceId"] == reference["id"]
        assert project.settings_json["blocks"][0]["sourceIds"] == [str(asset.id)]
        assert await session.get(StudioProjectAsset, (project.id, asset.id))
        assert await session.scalar(select(CreativeDNA).where(CreativeDNA.candidate_id == UUID(reference["id"]))) is None
    file = await auth_client.get(f"/studio/assets/{ready['mediaAssetId']}/file")
    assert file.content == original.read_bytes()
    assert (await auth_client.post(route)).json()["id"] == ready["id"]


@pytest.mark.asyncio
async def test_failed_search_is_recorded_and_reported(auth_client, monkeypatch):
    from sqlalchemy import select
    from app.core.config import settings
    from app.db.base import SessionMaker
    from app.db.models import MiningSearchRun

    async def fail_search(*_args, **_kwargs):
        raise RuntimeError("transient")

    monkeypatch.setattr(settings, "creative_mining_enabled", True)
    monkeypatch.setattr(settings, "youtube_api_key", "test-key")
    monkeypatch.setattr(YouTubeProvider, "search", fail_search)
    response = await auth_client.post("/studio/mining/search", json={"query": "gaming"})
    assert response.status_code == 503
    assert response.json()["code"] == "SOURCE_ERROR"
    async with SessionMaker() as session:
        run = await session.scalar(select(MiningSearchRun).where(MiningSearchRun.query == "gaming"))
        assert run.status == "failed"
        assert run.error_code == "SOURCE_ERROR"


@pytest.mark.asyncio
async def test_recent_search_is_cached_and_daily_budget_is_enforced(auth_client, monkeypatch):
    from app.core.config import settings

    calls = []

    async def fake_search(_self, query, **_kwargs):
        calls.append(query)
        return [ReferenceMetadata("youtube", "AbC_123-xyz",
                                  "https://www.youtube.com/watch?v=AbC_123-xyz",
                                  "Example", "", None, "Channel", datetime.now(UTC),
                                  24, 1000, 40, 5, None, None, None)]

    monkeypatch.setattr(settings, "creative_mining_enabled", True)
    monkeypatch.setattr(settings, "youtube_api_key", "test-key")
    monkeypatch.setattr(settings, "mining_max_searches_per_day", 1)
    monkeypatch.setattr(YouTubeProvider, "search", fake_search)
    first = await auth_client.post("/studio/mining/search", json={"query": "gaming"})
    repeat = await auth_client.post("/studio/mining/search", json={"query": "gaming"})
    over_budget = await auth_client.post("/studio/mining/search", json={"query": "podcast"})
    assert first.status_code == repeat.status_code == 200
    assert first.json()[0]["id"] == repeat.json()[0]["id"]
    assert calls == ["gaming"]
    assert over_budget.status_code == 429
    assert over_budget.json()["code"] == "SEARCH_DAILY_LIMIT_REACHED"
    config = await auth_client.get("/studio/mining/config")
    assert config.status_code == 200
    assert config.json()["searchesUsedToday"] == 1
    queries = await auth_client.get("/studio/mining/queries/performance")
    assert queries.status_code == 200
    assert queries.json()[0]["query"] == "gaming"
    assert queries.json()[0]["found"] == 1
    assert queries.json()[0]["saved"] == 0


@pytest.mark.asyncio
async def test_long_search_preserves_exclusions_without_history_overflow_or_cache_collision(auth_client, monkeypatch):
    from uuid import UUID
    from app.core.config import settings
    from app.db.base import SessionMaker
    from app.db.models import MiningSearchRun
    from app.services.creative_mining import search_youtube
    calls = []
    async def fake_search(_self, query, **kwargs):
        calls.append(query)
        return []
    monkeypatch.setattr(settings, 'creative_mining_enabled', True)
    monkeypatch.setattr(settings, 'youtube_api_key', 'test-key')
    monkeypatch.setattr(YouTubeProvider, 'search', fake_search)
    owner = UUID((await auth_client.get('/auth/me')).json()['id'])
    prefix = 'gaming ' + 'scene ' * 25
    queries = [prefix + '-"long tutorials"', prefix + '-"full interviews"']
    async with SessionMaker() as session:
        for query in [queries[0], queries[0], queries[1]]:
            assert await search_youtube(session, owner, query) == []
        rows = list(await session.scalars(select(MiningSearchRun).where(MiningSearchRun.user_id == owner)))
        assert len(rows) == 2
        assert all(len(row.query) <= 150 for row in rows)
        assert {row.filters_json['fullQuery'] for row in rows} == set(queries)
    assert calls == queries


@pytest.mark.asyncio
async def test_manual_profile_scan_runs_in_worker_and_clears_queue(auth_client, monkeypatch):
    from app.core.config import settings
    from app.services import creative_mining

    calls = []

    async def fake_search(_session, _user_id, query, **_kwargs):
        calls.append(query)
        return []

    monkeypatch.setattr(settings, "creative_mining_enabled", True)
    monkeypatch.setattr(settings, "youtube_api_key", "test-key")
    monkeypatch.setattr(creative_mining, "search_youtube", fake_search)
    created = await auth_client.post("/studio/mining/profiles", json={
        "name": "Gaming", "keywords": ["gaming", "reaction"], "is_active": False,
    })
    assert created.status_code == 200, created.text
    profile_id = created.json()["id"]
    queued = await auth_client.post(f"/studio/mining/profiles/{profile_id}/scan")
    assert queued.status_code == 202, queued.text
    assert queued.json()["profile"]["scanRequestedAt"] is not None
    await creative_mining.scan_due_profiles()
    after = await auth_client.get("/studio/mining/profiles")
    assert after.status_code == 200
    assert after.json()[0]["scanRequestedAt"] is None
    assert after.json()[0]["lastScannedAt"] is not None
    assert calls == ["gaming", "reaction"]


def test_only_canonical_youtube_video_urls_are_accepted():
    assert youtube_id_from_url("https://youtu.be/AbC_123-xyz?t=10") == "AbC_123-xyz"
    assert youtube_id_from_url("https://www.youtube.com/shorts/AbC_123-xyz") == "AbC_123-xyz"
    for value in ("https://youtube.com.evil.test/watch?v=AbC_123-xyz",
                  "file:///watch?v=AbC_123-xyz", "https://127.0.0.1/watch?v=AbC_123-xyz",
                  "https://youtube.com:bad/watch?v=AbC_123-xyz"):
        with pytest.raises(MiningProviderError):
            youtube_id_from_url(value)


def test_tiktok_manual_reference_accepts_only_canonical_video_urls():
    video_id, canonical = tiktok_video_from_url(
        "https://www.tiktok.com/@example.user/video/7080213458555737986?is_copy_url=1")
    assert video_id == "7080213458555737986"
    assert canonical == "https://www.tiktok.com/@example.user/video/7080213458555737986"
    for value in ("https://tiktok.com.evil.test/@example/video/7080213458555737986",
                  "https://vm.tiktok.com/abc", "file:///video/7080213458555737986",
                  "https://tiktok.com:123/@example/video/7080213458555737986"):
        with pytest.raises(MiningProviderError):
            tiktok_video_from_url(value)


@pytest.mark.asyncio
async def test_manual_tiktok_reference_has_no_invented_metrics(auth_client):
    response = await auth_client.post("/studio/mining/references", json={
        "url": "https://www.tiktok.com/@example.user/video/7080213458555737986",
    })
    assert response.status_code == 200, response.text
    assert response.json()["provider"] == "tiktok"
    assert response.json()["views"] is None
    assert response.json()["usageType"] == "REFERENCE_ONLY"
    refresh = await auth_client.post(f"/studio/mining/candidates/{response.json()['id']}/refresh")
    assert refresh.status_code == 422
    assert refresh.json()["code"] == "UNSUPPORTED_PROVIDER"


@pytest.mark.asyncio
async def test_search_uses_official_metadata_endpoint_and_keeps_missing_counts_unknown():
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append((request.url.path, dict(request.url.params)))
        if request.url.path.endswith("/search"):
            return httpx.Response(200, json={"items": [{"id": {"videoId": "AbC_123-xyz"}}]})
        if request.url.path.endswith("/channels"):
            return httpx.Response(200, json={"items": [{"id": "UCtestchannel",
                                                      "statistics": {"subscriberCount": "5000"}}]})
        return httpx.Response(200, json={"items": [{
            "id": "AbC_123-xyz",
            "snippet": {"title": "Test", "channelId": "UCtestchannel",
                        "channelTitle": "Channel", "publishedAt": "2026-11-05T10:00:00Z"},
            "contentDetails": {"duration": "PT24S"}, "statistics": {"viewCount": "1500"},
        }]})

    provider = YouTubeProvider("test-key", transport=httpx.MockTransport(respond))
    rows = await provider.search("gaming reaction", region="US", language="en",
                                 duration="short", channel_id="UCtestchannel",
                                 order="viewCount", limit=10,
                                 published_before=datetime(2026, 11, 5, 12, tzinfo=UTC))
    assert len(rows) == 1
    assert rows[0].duration_seconds == 24
    assert rows[0].views == 1500
    assert rows[0].likes is None
    assert rows[0].channel_subscribers == 5000
    assert requests[0][1]["regionCode"] == "US"
    assert requests[0][1]["relevanceLanguage"] == "en"
    assert requests[0][1]["videoDuration"] == "short"
    assert requests[0][1]["channelId"] == "UCtestchannel"
    assert requests[0][1]["order"] == "viewCount"
    assert requests[0][1]["publishedBefore"] == "2026-11-05T12:00:00Z"
    assert requests[1][1]["part"] == "snippet,contentDetails,statistics,status"
    assert requests[2][1]["part"] == "statistics"


@pytest.mark.asyncio
async def test_velocity_requires_two_distinct_observations():
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime(2026, 11, 5, 12, tzinfo=UTC)
    candidate = CreativeCandidate(id=uuid4(), user_id=uuid4(), provider="youtube",
                                  provider_reference_id="AbC_123-xyz", url="https://youtube.com/watch?v=AbC_123-xyz",
                                  title="Test", channel_name="Channel", published_at=now - timedelta(hours=3))

    def item(views: int, subscribers: int | None = None) -> ReferenceMetadata:
        return ReferenceMetadata("youtube", "AbC_123-xyz", candidate.url, "Test", "", None,
                                 "Channel", now - timedelta(hours=3), 24, views, 100, 10, None, None, None,
                                 subscribers)

    async with sessions() as db:
        db.add(candidate)
        await db.flush()
        await record_metrics(db, candidate, item(1000), now=now)
        assert candidate.views_velocity is None
        assert candidate.trend_score is None
        await db.flush()
        await record_metrics(db, candidate, item(2000), now=now + timedelta(hours=1))
        assert candidate.views_velocity == 1000
        assert candidate.views_velocity_1h == 1000
        assert candidate.views_velocity_6h is None
        assert candidate.trend_score is not None
        await db.flush()
        await record_metrics(db, candidate, item(4000, 5000), now=now + timedelta(hours=2))
        assert candidate.views_velocity == 2000
        assert candidate.velocity_acceleration == 1000
        assert candidate.relative_performance_score is not None
        assert candidate.channel_subscribers == 5000
        await db.flush()
        await record_metrics(db, candidate, item(10000, 5000), now=now + timedelta(hours=6))
        assert candidate.views_velocity_6h == 1500
        await db.flush()
        await record_metrics(db, candidate, item(25000, 5000), now=now + timedelta(hours=24))
        assert candidate.views_velocity_24h == 1000
        from dataclasses import replace
        await db.flush()
        await record_metrics(db, candidate, replace(item(25000), views=None, likes=150, comments=None),
                             now=now + timedelta(hours=25))
        assert candidate.views == 25000
        assert candidate.likes == 150
        assert candidate.comments == 10
        assert candidate.views_velocity is None
        snapshots = (await db.scalars(__import__("sqlalchemy").select(CreativeMetricSnapshot))).all()
        assert len(snapshots) == 6
    await engine.dispose()


def test_trend_weights_are_configurable_without_inventing_missing_signals(monkeypatch):
    from app.core.config import settings

    now = datetime(2026, 11, 5, 12, tzinfo=UTC)
    candidate = CreativeCandidate(published_at=now, views=1000, views_velocity=100,
                                  relative_performance_score=82)
    monkeypatch.setattr(settings, "mining_trend_weights", {"channel": 100})
    assert _score(candidate, now) == 82
    candidate.relative_performance_score = None
    assert _score(candidate, now) is None


async def test_ai_thumbnail_suggestion_cannot_claim_unseen_timeline(monkeypatch):
    from app.services import creative_mining_analysis,ai_gateway

    requests = []

    async def respond(stage,body):
        assert stage=='reference_dna_suggestion'
        requests.append(body)
        return {"output": [{"type": "message", "content": [{
            "type": "output_text", "text": __import__("json").dumps({
                "hook_type": "REACTION_FIRST", "structure": "RESULT_FIRST", "pacing": "FAST",
                "emotion": "SURPRISE", "payoff_time": 12.0, "why_it_works": "Visible reaction",
            }),
        }]}]}

    monkeypatch.setattr(ai_gateway,'request',respond)
    candidate = CreativeCandidate(title="Reaction", channel_name="Channel",
                                  thumbnail_url="https://i.ytimg.com/vi/Analy123456/default.jpg",
                                  metadata_json={"description": "Visible result"})
    result = await creative_mining_analysis.suggest_reference_dna(candidate)
    assert result["hook_type"] == "REACTION_FIRST"
    assert result["structure"] is None
    assert result["pacing"] is None
    assert result["payoff_time"] is None
    assert result["confirmed"] is False
    body = requests[0]
    assert body["text"]["format"]["strict"] is True
    assert body["input"][0]["content"][1]["type"] == "input_image"


@pytest.mark.asyncio
async def test_mining_alert_requires_measured_growth_and_is_sent_once(auth_client):
    from sqlalchemy import func, select
    from app.db.base import SessionMaker
    from app.db.models import MiningAlertEvent, MiningProfile, Notification
    from app.services.creative_mining import emit_alert_for_candidate

    response = await auth_client.post("/studio/mining/profiles", json={
        "name": "Fast clips", "keywords": ["gaming"],
        "min_trend_score": 50, "min_velocity": 500, "min_views": 3000,
        "min_engagement_rate": 0.03, "vertical": "Gaming", "theme": "Reaction",
    })
    assert response.status_code == 200, response.text
    profile_id = __import__("uuid").UUID(response.json()["id"])
    now = datetime.now(UTC)
    async with SessionMaker() as db:
        profile = await db.get(MiningProfile, profile_id)
        profile.is_active = True
        candidate = CreativeCandidate(user_id=profile.user_id, profile_id=profile_id,
                                      provider="youtube", provider_reference_id="Alert123456",
                                      url="https://www.youtube.com/watch?v=Alert123456",
                                      title="Growing clip", channel_name="Channel",
                                      metadata_json={"vertical": "Gaming", "theme": "Reaction"},
                                      published_at=now - timedelta(hours=2))
        db.add(candidate)
        await db.flush()

        def item(views: int) -> ReferenceMetadata:
            return ReferenceMetadata("youtube", "Alert123456", candidate.url, candidate.title,
                                     "", None, "Channel", candidate.published_at, 20,
                                     views, 100, 10, None, None, None)

        await record_metrics(db, candidate, item(1000), now=now)
        assert not await emit_alert_for_candidate(db, candidate, profile_id)
        await db.flush()
        await record_metrics(db, candidate, item(1100), now=now + timedelta(hours=1))
        assert not await emit_alert_for_candidate(db, candidate, profile_id)
        await db.flush()
        await record_metrics(db, candidate, item(3100), now=now + timedelta(hours=2))
        assert await emit_alert_for_candidate(db, candidate, profile_id)
        assert not await emit_alert_for_candidate(db, candidate, profile_id)
        await db.commit()
        assert await db.scalar(select(func.count()).select_from(MiningAlertEvent)) == 1
        assert await db.scalar(select(func.count()).select_from(Notification)) == 1
    alerts = await auth_client.get("/studio/mining/alerts")
    assert alerts.status_code == 200, alerts.text
    assert len(alerts.json()) == 1
    assert alerts.json()[0]["title"] == "Growing clip"


@pytest.mark.asyncio
async def test_fresh_discovered_references_receive_automatic_second_measurement(auth_client, monkeypatch):
    from sqlalchemy import select
    from app.core.config import settings
    from app.db.base import SessionMaker
    from app.services.creative_mining import refresh_tracking_candidates

    added = await auth_client.post("/studio/mining/references", json={
        "url": "https://youtu.be/Fresh123456",
    })
    assert added.status_code == 200, added.text
    candidate_id = __import__("uuid").UUID(added.json()["id"])
    now = datetime.now(UTC)
    async with SessionMaker() as db:
        row = await db.get(CreativeCandidate, candidate_id)
        row.status = "DISCOVERED"
        row.published_at = now - timedelta(hours=2)
        row.views = 1000
        db.add(CreativeMetricSnapshot(candidate_id=row.id,
                                      collected_at=now - timedelta(hours=1), views=1000,
                                      likes=10, comments=1))
        await db.commit()

    async def fake_get_many(_self, ids):
        assert ids == ["Fresh123456"]
        return [ReferenceMetadata("youtube", ids[0], "https://www.youtube.com/watch?v=Fresh123456",
                                  "Fresh clip", "", None, "Channel", now - timedelta(hours=2),
                                  25, 3000, 60, 5, None, None, None)]

    monkeypatch.setattr(settings, "creative_mining_enabled", True)
    monkeypatch.setattr(settings, "youtube_api_key", "test-key")
    monkeypatch.setattr(YouTubeProvider, "get_many", fake_get_many)
    await refresh_tracking_candidates()
    async with SessionMaker() as db:
        row = await db.get(CreativeCandidate, candidate_id)
        assert row.views == 3000
        assert row.views_velocity is not None and row.views_velocity > 1900
        assert row.trend_score is not None
        snaps = list(await db.scalars(select(CreativeMetricSnapshot).where(
            CreativeMetricSnapshot.candidate_id == candidate_id)))
        assert len(snaps) == 2


@pytest.mark.asyncio
async def test_candidate_feed_filters_and_pagination(auth_client):
    from app.db.base import SessionMaker

    ids = []
    for video_id in ("Filter12345", "Filter54321"):
        created = await auth_client.post("/studio/mining/references", json={
            "url": f"https://youtu.be/{video_id}",
        })
        assert created.status_code == 200, created.text
        ids.append(__import__("uuid").UUID(created.json()["id"]))
    async with SessionMaker() as db:
        first = await db.get(CreativeCandidate, ids[0])
        second = await db.get(CreativeCandidate, ids[1])
        first.title, first.views, first.views_velocity, first.trend_score = "Gaming win", 5000, 900, 85
        second.title, second.views, second.views_velocity, second.trend_score = "Podcast talk", 50, 2, 20
        await db.commit()
    filtered = await auth_client.get("/studio/mining/candidates", params={
        "feed": "saved", "q": "gaming", "min_views": 1000, "min_velocity": 500, "min_trend": 70,
    })
    assert filtered.status_code == 200, filtered.text
    assert len(filtered.json()) == 1
    assert filtered.json()[0]["providerReferenceId"] == "Filter12345"
    page = await auth_client.get("/studio/mining/candidates", params={
        "feed": "saved", "limit": 1, "offset": 1,
    })
    assert page.status_code == 200, page.text
    assert len(page.json()) == 1
    labels = await auth_client.patch(f"/studio/mining/candidates/{ids[0]}", json={
        "vertical": "Gaming", "theme": "Reaction", "tags": ["Fast", "Fast", "US"],
    })
    assert labels.status_code == 200, labels.text
    assert labels.json()["metadata"]["tags"] == ["Fast", "US"]
    labeled_feed = await auth_client.get("/studio/mining/candidates", params={
        "feed": "saved", "provider": "youtube", "vertical": "gaming", "theme": "reaction",
    })
    assert [row["id"] for row in labeled_feed.json()] == [str(ids[0])]
    from app.services.creative_mining import upsert_candidate
    async with SessionMaker() as db:
        labeled = await db.get(CreativeCandidate, ids[0])
        await upsert_candidate(db, labeled.user_id, ReferenceMetadata(
            "youtube", "Filter12345", labeled.url, "Updated title", "New description",
            None, "Channel", None, 24, 6000, 20, 3, None, "en", None))
        await db.commit()
        assert (await db.get(CreativeCandidate, ids[0])).metadata_json["tags"] == ["Fast", "US"]
    confirmed = await auth_client.put(f"/studio/mining/candidates/{ids[0]}/dna", json={
        "hook_type": "REACTION_FIRST", "structure": "RESULT_FIRST", "pacing": "FAST",
        "emotion": "SURPRISE", "confirmed": True,
    })
    assert confirmed.status_code == 200, confirmed.text
    references = await auth_client.get("/studio/mining/candidates", params={"feed": "references"})
    ready = await auth_client.get("/studio/mining/candidates", params={"feed": "ready"})
    assert [row["id"] for row in references.json()] == [str(ids[0])]
    assert [row["id"] for row in ready.json()] == [str(ids[0])]
    rejected = await auth_client.patch(f"/studio/mining/candidates/{ids[1]}", json={"status": "REJECTED"})
    assert rejected.status_code == 200
    rejected_feed = await auth_client.get("/studio/mining/candidates", params={"feed": "rejected"})
    assert [row["id"] for row in rejected_feed.json()] == [str(ids[1])]
    kpis = await auth_client.get("/studio/mining/kpis")
    assert kpis.status_code == 200, kpis.text
    assert kpis.json()["foundToday"] == 2
    assert kpis.json()["saved"] == 1


@pytest.mark.asyncio
async def test_one_reference_can_alert_multiple_search_profiles(auth_client):
    from sqlalchemy import func, select
    from app.db.base import SessionMaker
    from app.db.models import MiningAlertEvent, MiningProfile, MiningProfileCandidate
    from app.services.creative_mining import emit_linked_alerts, link_candidate_profile

    first = await auth_client.post("/studio/mining/profiles", json={
        "name": "Gaming US", "keywords": ["gaming"], "min_velocity": 100,
    })
    second = await auth_client.post("/studio/mining/profiles", json={
        "name": "Reaction US", "keywords": ["reaction"], "min_velocity": 100,
    })
    assert first.status_code == second.status_code == 200
    first_id = __import__("uuid").UUID(first.json()["id"])
    second_id = __import__("uuid").UUID(second.json()["id"])
    async with SessionMaker() as db:
        one = await db.get(MiningProfile, first_id)
        two = await db.get(MiningProfile, second_id)
        one.is_active = two.is_active = True
        candidate = CreativeCandidate(user_id=one.user_id, profile_id=first_id,
                                      provider="youtube", provider_reference_id="Multi123456",
                                      url="https://www.youtube.com/watch?v=Multi123456",
                                      title="Shared result", channel_name="Channel",
                                      published_at=datetime.now(UTC) - timedelta(hours=2),
                                      views_velocity=500, trend_score=80)
        db.add(candidate)
        await db.flush()
        await link_candidate_profile(db, candidate, first_id)
        await link_candidate_profile(db, candidate, second_id)
        await emit_linked_alerts(db, candidate)
        await emit_linked_alerts(db, candidate)
        await db.commit()
        assert await db.scalar(select(func.count()).select_from(MiningProfileCandidate)) == 2
        assert await db.scalar(select(func.count()).select_from(MiningAlertEvent)) == 2


async def test_confirmed_reference_is_linked_to_owned_creative_job(auth_client, monkeypatch):
    from app.api.routes import studio
    from app.db.base import SessionMaker
    from app.services.ffmpeg import MediaInfo

    async def probe(_path):
        return MediaInfo(duration=120, width=1080, height=1920, fps=30, video_codec="h264")

    async def no_enqueue(*_args, **_kwargs):
        return True

    monkeypatch.setattr(studio.ff, "probe", probe)
    monkeypatch.setattr(studio, "enqueue", no_enqueue)
    reference = await auth_client.post("/studio/mining/references", json={
        "url": "https://youtu.be/AbC_123-xyz",
    })
    assert reference.status_code == 200, reference.text
    reference_id = reference.json()["id"]
    uploaded = await auth_client.post("/studio/assets/upload", files={
        "file": ("owned.mp4", b"video-data", "video/mp4"),
    })
    assert uploaded.status_code == 201, uploaded.text
    project = await auth_client.post("/studio/projects", json={
        "name": "Owned source", "assetIds": [uploaded.json()["id"]],
    })
    assert project.status_code == 201, project.text
    route = f"/studio/projects/{project.json()['id']}/creative"
    request = {"assetId": uploaded.json()["id"], "count": 5,
               "minSeconds": 20, "maxSeconds": 35, "referenceId": reference_id}
    unreviewed = await auth_client.post(route, json=request)
    assert unreviewed.status_code == 422
    assert unreviewed.json()["code"] == "REFERENCE_DNA_NOT_CONFIRMED"
    confirmed = await auth_client.put(f"/studio/mining/candidates/{reference_id}/dna", json={
        "hook_type": "REACTION_FIRST", "structure": "RESULT_FIRST",
        "pacing": "FAST", "emotion": "SURPRISE", "confirmed": True,
    })
    assert confirmed.status_code == 200, confirmed.text
    started = await auth_client.post(route, json=request)
    assert started.status_code == 202, started.text
    performance = await auth_client.get(f"/studio/mining/candidates/{reference_id}/performance")
    assert performance.status_code == 200, performance.text
    assert performance.json()["publishedPosts"] == 0
    second_reference = await auth_client.post("/studio/mining/references", json={
        "url": "https://youtu.be/Def_123-xyz",
    })
    assert second_reference.status_code == 200, second_reference.text
    second_id = second_reference.json()["id"]
    reviewed = await auth_client.put(f"/studio/mining/candidates/{second_id}/dna", json={
        "hook_type": "QUESTION", "structure": "STORY",
        "pacing": "MEDIUM", "emotion": "CURIOSITY", "confirmed": True,
    })
    assert reviewed.status_code == 200, reviewed.text
    second_job = await auth_client.post(route, json={**request, "referenceId": second_id})
    assert second_job.status_code == 202, second_job.text
    assert second_job.json()["id"] != started.json()["id"]
    async with SessionMaker() as session:
        job = await session.get(StudioMediaJob, __import__("uuid").UUID(started.json()["id"]))
        assert job.payload_json["referenceId"] == reference_id
        assert job.payload_json["creativeDnaId"]
        assert job.payload_json["referenceStrategy"] == "RESULT_FIRST"
        assert job.payload_json["referencePattern"]["hook_type"] == "REACTION_FIRST"
        assert job.asset_id == __import__("uuid").UUID(uploaded.json()["id"])
        project_row = await session.get(StudioProject, __import__("uuid").UUID(project.json()["id"]))
        video = Video(user_id=project_row.user_id, name="Owned variant", source_path="owned.mp4")
        account = Account(user_id=project_row.user_id, login="test_mining_account", password_encrypted="test")
        session.add_all([video, account])
        await session.flush()
        session.add(StudioOutput(project_id=project_row.id, variant_number=1, kind="final",
                                 status=StudioOutputStatus.ready, video_id=video.id,
                                 metadata_json={"creative": {"referenceId": reference_id, "index": 0}}))
        for views in (100, 300, None):
            session.add(Post(account_id=account.id, video_id=video.id, scheduled_time=datetime.now(UTC),
                             status=PostStatus.published,
                             stats_json={"views": views, "collected_at": datetime.now(UTC).isoformat()}
                             if views is not None else None))
        await session.commit()
    performance = await auth_client.get(f"/studio/mining/candidates/{reference_id}/performance")
    assert performance.status_code == 200, performance.text
    assert performance.json()["readyOutputs"] == 1
    assert performance.json()["publishedPosts"] == 3
    assert performance.json()["measuredPosts"] == 2
    assert performance.json()["medianViews"] == 200
    from app.services.creative_mining_audit import record_published_event
    async with SessionMaker() as session:
        post = await session.scalar(select(Post).where(Post.video_id == video.id).order_by(Post.id))
        assert await record_published_event(session, post)
        assert not await record_published_event(session, post)
        await session.commit()
    audit = await auth_client.get(f"/studio/mining/audit?candidate_id={reference_id}")
    assert audit.status_code == 200, audit.text
    events = [row["eventType"] for row in audit.json()]
    assert events.count("candidate_found") == 1
    assert events.count("candidate_analyzed") == 1
    assert events.count("published") == 1
    patterns = await auth_client.get("/studio/mining/patterns")
    assert patterns.status_code == 200, patterns.text
    hook = next(row for row in patterns.json() if row["attribute"] == "hook_type")
    assert hook["value"] == "REACTION_FIRST"
    assert hook["posts"] == 3
    assert hook["measuredPosts"] == 2
    assert hook["medianViews"] == 200
    assert hook["p75Views"] is None  # Two measurements are not a useful percentile.


async def test_winner_funnel_uses_24h_observations_and_account_baseline(auth_client):
    from app.db.base import SessionMaker
    from app.db.models import (CreativeSource, CreativeVariant, MediaAsset, PostMetricSnapshot,
                               StudioAssetType)

    project = await auth_client.post("/studio/projects", json={"name": "Winner funnel"})
    assert project.status_code == 201, project.text
    now = datetime.now(UTC)
    async with SessionMaker() as session:
        owner = await session.get(StudioProject, __import__("uuid").UUID(project.json()["id"]))
        reference = CreativeCandidate(user_id=owner.user_id, provider="youtube",
                                      provider_reference_id="Win_123-xyz", url="https://youtu.be/Win_123-xyz",
                                      title="Winning pattern", channel_name="Channel", status="SAVED")
        asset = MediaAsset(user_id=owner.user_id, type=StudioAssetType.video,
                           source_path="owned.mp4", filename="owned.mp4", mime_type="video/mp4", size_bytes=1)
        video = Video(user_id=owner.user_id, name="Winner", source_path="owned.mp4")
        baseline_video = Video(user_id=owner.user_id, name="Baseline", source_path="baseline.mp4")
        account = Account(user_id=owner.user_id, login="winner_account", password_encrypted="test")
        session.add_all([reference, asset, video, baseline_video, account])
        await session.flush()
        job = StudioMediaJob(user_id=owner.user_id, project_id=owner.id, asset_id=asset.id,
                             kind="creative_analysis", status="ready")
        session.add(job)
        await session.flush()
        source = CreativeSource(user_id=owner.user_id, asset_id=asset.id)
        session.add(source)
        await session.flush()
        variant = CreativeVariant(user_id=owner.user_id, project_id=owner.id, source_id=source.id,
                                  analysis_job_id=job.id, plan_index=0, generation_seed=1,
                                  plan_json={"referenceId": str(reference.id)})
        session.add(variant)
        await session.flush()
        session.add(StudioOutput(project_id=owner.id, variant_number=1, kind="final",
                                 status=StudioOutputStatus.ready, video_id=video.id, generation_seed=1,
                                 metadata_json={"creative": {"index": 0, "referenceId": str(reference.id),
                                                              "variantId": str(variant.id)}}))
        await session.flush()
        for views in (10, 20, 30, 40, 50, 100):
            post = Post(account_id=account.id, video_id=video.id if views == 100 else baseline_video.id,
                        scheduled_time=now - timedelta(hours=24), actual_time=now - timedelta(hours=24),
                        status=PostStatus.published)
            session.add(post)
            await session.flush()
            session.add(PostMetricSnapshot(post_id=post.id, observed_at=now, views=views))
        session.add(Post(account_id=account.id, video_id=video.id,
                         scheduled_time=now, actual_time=now, status=PostStatus.published))
        await session.commit()
    response = await auth_client.get("/studio/mining/funnel")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["savedReferences"] == 1
    assert result["referencesWithVariants"] == 1
    assert result["variantsCreated"] == 1
    assert result["variantsPublished"] == 1
    assert result["publishedPosts"] == 2
    assert result["postsEvaluated24h"] == 1
    assert result["winningPosts"] == 1
    assert result["winningReferences"] == 1


async def test_ai_suggestion_is_queued_and_needs_operator_confirmation(auth_client, monkeypatch):
    from sqlalchemy import select
    from app.core.config import settings
    from app.db.base import SessionMaker
    from app.services import creative_mining_analysis, studio_media

    monkeypatch.setattr(settings, "creative_mining_enabled", True)
    monkeypatch.setattr(settings, "creative_text_api_key", "test-key")

    async def suggest(_candidate):
        return {"hook_type": "REACTION_FIRST", "structure": None, "pacing": None,
                "emotion": "SURPRISE", "payoff_time": None, "why_it_works": "Visible reaction",
                "confirmed": False, "evidence": ["thumbnail", "metadata"]}

    monkeypatch.setattr(creative_mining_analysis, "suggest_reference_dna", suggest)
    reference = await auth_client.post("/studio/mining/references", json={
        "url": "https://youtu.be/Analy123456",
    })
    assert reference.status_code == 200, reference.text
    candidate_id = reference.json()["id"]
    queued = await auth_client.post(f"/studio/mining/candidates/{candidate_id}/analyze")
    assert queued.status_code == 202, queued.text
    again = await auth_client.post(f"/studio/mining/candidates/{candidate_id}/analyze")
    assert again.json()["id"] == queued.json()["id"]
    await studio_media.run_media_job(queued.json()["id"])
    job = await auth_client.get(f"/studio/mining/candidates/{candidate_id}/analysis")
    assert job.json()["status"] == "ready"
    candidate = await auth_client.get(f"/studio/mining/candidates/{candidate_id}")
    assert candidate.json()["dna"]["evidenceType"] == "thumbnail_metadata_ai"
    assert candidate.json()["dna"]["confirmed"] is False
    assert candidate.json()["status"] == "SAVED"
    async with SessionMaker() as session:
        dna = await session.scalar(select(CreativeDNA))
        assert dna.confirmed_at is None
