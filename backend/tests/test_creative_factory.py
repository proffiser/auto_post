"""Creative plans preserve source meaning and use the existing Studio queue."""

import uuid
import subprocess
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import CreativeSource, CreativeVariant, StudioMediaJob, StudioOutput, StudioOutputStatus, StudioProject
from app.services.creative_factory import build_plans, score_visual_plans, similarity_warnings, validate_plan
from app.services.ffmpeg import MediaInfo, ffmpeg_bin, normalize_filter
from app.services import studio_media, studio_render


def _words():
    words = []
    for episode in range(3):
        base = episode * 42
        for sentence in range(8):
            for part, token in enumerate(("We", "found", "the", "answer.")):
                start = base + sentence * 3.7 + part * 0.7
                words.append({"start": start, "end": start + 0.5, "word": token})
    return words


async def test_creative_performance_keeps_missing_metrics_unknown(auth_client):
    from app.db.models import Account, Post, PostMetricSnapshot, PostStatus, Video

    project = await auth_client.post("/studio/projects", json={"name": "Metrics"})
    assert project.status_code == 201, project.text
    project_id = uuid.UUID(project.json()["id"])
    async with SessionMaker() as session:
        owner = await session.get(StudioProject, project_id)
        video = Video(user_id=owner.user_id, name="Measured variant", source_path="source.mp4")
        account = Account(user_id=owner.user_id, login="metrics_account", password_encrypted="test")
        session.add_all([video, account])
        await session.flush()
        session.add(StudioOutput(project_id=project_id, variant_number=1, kind="final",
                                 status=StudioOutputStatus.ready, video_id=video.id,
                                 metadata_json={"creative": {"index": 0}}))
        for index, stats in enumerate((
            {"views": None, "likes": 3, "collected_at": datetime.now(UTC).isoformat()},
            {"collected_at": datetime.now(UTC).isoformat()},
        )):
            post = Post(account_id=account.id, video_id=video.id,
                             scheduled_time=datetime.now(UTC), status=PostStatus.published,
                             actual_time=datetime.now(UTC) - timedelta(hours=1) if index == 0 else None,
                             stats_json=stats)
            session.add(post)
            await session.flush()
            if index == 0:
                session.add(PostMetricSnapshot(post_id=post.id, observed_at=datetime.now(UTC),
                                               views=120, likes=3))
        await session.commit()

    response = await auth_client.get(f"/studio/projects/{project_id}/creative/performance")
    assert response.status_code == 200, response.text
    row = response.json()[0]
    assert row["posts"] == 2
    assert row["measuredPosts"] == 1
    assert row["views"] is None
    assert row["likes"] == 3
    assert row["comments"] is None
    assert row["shares"] is None
    assert row["viewsByWindow"] == {"10m": None, "1h": 120, "6h": None,
                                     "24h": None, "48h": None}
    assert row["measuredPostsByWindow"]["1h"] == 1


def test_plans_use_distinct_complete_episodes_without_padding_with_duplicates():
    plans = build_plans(_words(), [], 130, count=5, min_seconds=20, max_seconds=35, asset_id="source")
    assert len(plans) == 5
    assert len({plan["sourceStart"] for plan in plans}) == 3
    assert [plan["strategy"] for plan in plans[:3]] == ["REACTION_FIRST", "QUESTION_HOOK", "RESULT_FIRST"]
    assert len({(plan["sourceStart"], plan["strategy"], tuple((span["start"], span["end"]) for span in plan["segments"])) for plan in plans}) == 5
    # A different strategy label must not hide overlapping legacy edits.
    assert any(plan["similarityWarning"] for plan in plans)
    for plan in plans:
        validate_plan(plan, 130, 20, 35)
        assert plan["subtitleSegments"]


def test_visual_source_without_speech_still_yields_reviewable_plans():
    plans = build_plans([], [{"start": 0, "end": 14}, {"start": 14, "end": 32},
                             {"start": 32, "end": 64}], 64,
                        count=5, min_seconds=15, max_seconds=30, asset_id="source")
    assert len(plans) >= 2
    assert all(not plan["subtitles"] and not plan["hookText"] for plan in plans)
    assert all(plan["segments"][0]["end"] <= 64 for plan in plans)


def test_similarity_and_manual_crop_are_explicit():
    plans = [
        {"index": 0, "strategy": "STORY", "segments": [{"start": 2, "end": 22}]},
        {"index": 1, "strategy": "STORY", "segments": [{"start": 2.2, "end": 22.2}]},
        {"index": 2, "strategy": "RESULT_FIRST", "segments": [{"start": 2, "end": 22}]},
    ]
    similarity_warnings(plans)
    assert plans[0]["similarTo"] == [1, 2]
    assert plans[1]["similarityWarning"]
    assert plans[2]["similarityWarning"]
    assert "(in_w-out_w)*0.2500" in normalize_filter(fit_mode="cover", crop_x=0.25)
    with pytest.raises(ValueError):
        normalize_filter(fit_mode="cover", crop_x=1.5)


@pytest.mark.real_ffmpeg
def test_visual_fallback_samples_motion_and_audio(tmp_path):
    source = tmp_path / "moving.mp4"
    subprocess.run([ffmpeg_bin(), "-f", "lavfi", "-i", "testsrc2=s=160x90:r=10:d=5",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=5",
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                    "-shortest", "-y", str(source)], check=True, capture_output=True, timeout=40)
    plans = [{"index": 0, "sourceStart": 0, "sourceEnd": 5, "sourceScore": 0}]
    score_visual_plans(plans, source, has_audio=True)
    assert plans[0]["visualSignals"]["motion"] > 0
    assert plans[0]["visualSignals"]["audioPeakDb"] is not None
    assert plans[0]["sourceScore"] > 0


async def test_analysis_persists_source_and_variant_entities(auth_client, monkeypatch):
    from app.api.routes import studio

    async def probe(_path):
        return MediaInfo(duration=130, width=1080, height=1920, fps=30, video_codec="h264", audio_codec="aac")

    async def no_enqueue(*_args, **_kwargs):
        return True

    async def scenes(_asset_id):
        return []

    monkeypatch.setattr(studio.ff, "probe", probe)
    monkeypatch.setattr(studio, "enqueue", no_enqueue)
    monkeypatch.setattr(studio_media, "subtitles_available", lambda: True)
    monkeypatch.setattr(studio_media, "source_timings", lambda *_args, **_kwargs: _words())
    monkeypatch.setattr(studio_render, "detect_scenes", scenes)
    uploaded = await auth_client.post("/studio/assets/upload", files={"file": ("source.mp4", b"video-data", "video/mp4")})
    project = await auth_client.post("/studio/projects", json={"name": "Analysis", "assetIds": [uploaded.json()["id"]]})
    started = await auth_client.post(f"/studio/projects/{project.json()['id']}/creative", json={
        "assetId": uploaded.json()["id"], "count": 5, "minSeconds": 20, "maxSeconds": 35},
        headers={"Idempotency-Key": "creative-analysis-1"})
    assert started.status_code == 202, started.text
    await studio_media.run_media_job(started.json()["id"])
    job = (await auth_client.get(f"/studio/jobs/{started.json()['id']}")).json()
    assert job["status"] == "ready", job
    assert len(job["resultJson"]["plans"]) == 5
    assert len(job["resultJson"]["moments"]) == 5
    repeated = await auth_client.post("/studio/creative/analyses", json={
        "projectId": project.json()["id"], "sourceAssetId": uploaded.json()["id"],
        "count": 5, "durationMinSec": 20, "durationMaxSec": 35},
        headers={"Idempotency-Key": "creative-analysis-1"})
    assert repeated.json()["id"] == job["id"]
    created_plans = await auth_client.post("/studio/creative/variants", json={
        "projectId": project.json()["id"], "sourceAssetId": uploaded.json()["id"],
        "count": 5, "durationMinSec": 20, "durationMaxSec": 35})
    assert created_plans.status_code == 200, created_plans.text
    assert created_plans.json()["createdCount"] == 5
    listed = await auth_client.get("/studio/creative/variants", params={"project_id": project.json()["id"]})
    assert len(listed.json()) == 5
    first_id = listed.json()[0]["id"]
    assert (await auth_client.get(f"/studio/creative/variants/{first_id}")).json()["plan"]["variantId"] == first_id
    removed = await auth_client.delete(f"/studio/creative/variants/{first_id}")
    assert removed.status_code == 204, removed.text
    assert len((await auth_client.get("/studio/creative/variants", params={"project_id": project.json()["id"]})).json()) == 4
    async with SessionMaker() as session:
        source = await session.scalar(select(CreativeSource))
        assert source.analysis_status == "ready"
        variants = list(await session.scalars(select(CreativeVariant)))
        assert {str(row.id) for row in variants} == {plan["variantId"] for plan in job["resultJson"]["plans"]}


async def test_creative_plan_can_be_reviewed_and_queued(auth_client, monkeypatch):
    from app.api.routes import studio

    async def probe(_path):
        return MediaInfo(duration=65, width=1080, height=1920, fps=30, video_codec="h264")

    async def no_enqueue(*_args, **_kwargs):
        return True

    monkeypatch.setattr(studio.ff, "probe", probe)
    monkeypatch.setattr(studio, "enqueue", no_enqueue)
    uploaded = await auth_client.post("/studio/assets/upload", files={"file": ("source.mp4", b"video-data", "video/mp4")})
    assert uploaded.status_code == 201, uploaded.text
    asset_id = uploaded.json()["id"]
    created = await auth_client.post("/studio/projects", json={"name": "Creatives", "assetIds": [asset_id]})
    project_id = created.json()["id"]
    started = await auth_client.post(f"/studio/projects/{project_id}/creative", json={
        "assetId": asset_id, "count": 5, "minSeconds": 15, "maxSeconds": 30})
    assert started.status_code == 202, started.text
    job_id = started.json()["id"]
    again = await auth_client.post(f"/studio/projects/{project_id}/creative", json={
        "assetId": asset_id, "count": 5, "minSeconds": 15, "maxSeconds": 30})
    assert again.json()["id"] == job_id
    plan = {"index": 0, "assetId": asset_id, "strategy": "STORY", "hookText": "Original hook",
            "sourceStart": 1, "sourceEnd": 21, "sourceSentences": [],
            "segments": [{"start": 1, "end": 21}], "duration": 20, "subtitles": False,
            "fitMode": "cover", "bannerMode": "NO_BANNER", "ctaText": "", "text": "Complete story"}
    async with SessionMaker() as session:
        job = await session.get(StudioMediaJob, uuid.UUID(job_id))
        job.status = "ready"
        job.result_json = {"assetId": asset_id, "duration": 65, "plans": [plan]}
        await session.commit()
    saved = await auth_client.patch(f"/studio/projects/{project_id}/creative/{job_id}/plans/0", json={"hookText": "Edited hook"})
    assert saved.status_code == 200, saved.text
    assert saved.json()["resultJson"]["plans"][0]["hookText"] == "Edited hook"
    invalid = await auth_client.patch(f"/studio/projects/{project_id}/creative/{job_id}/plans/0", json={
        "segments": [{"start": 60, "end": 80}]})
    assert invalid.status_code == 422
    pending = await auth_client.post(f"/studio/projects/{project_id}/creative/render", json={"jobId": job_id, "indexes": [0]})
    assert pending.status_code == 409 and pending.json()["code"] == "CREATIVE_PREVIEW_NOT_APPROVED"
    preview = await auth_client.post(f"/studio/projects/{project_id}/creative/{job_id}/plans/0/preview")
    assert preview.status_code == 200, preview.text
    repeated = await auth_client.post(f"/studio/projects/{project_id}/creative/{job_id}/plans/0/preview")
    assert repeated.json()["id"] == preview.json()["id"]
    async with SessionMaker() as session:
        row = await session.get(StudioOutput, preview.json()["id"])
        row.status = StudioOutputStatus.ready
        row.approved = True
        await session.commit()
    queued = await auth_client.post(f"/studio/projects/{project_id}/creative/render", json={"jobId": job_id, "indexes": [0]},
                                    headers={"Idempotency-Key": "render-creative-1"})
    assert queued.status_code == 200, queued.text
    assert queued.json()[0]["metadataJson"]["creative"]["hookText"] == "Edited hook"
    duplicate = await auth_client.post(f"/studio/projects/{project_id}/creative/render", json={"jobId": job_id, "indexes": [0]},
                                       headers={"Idempotency-Key": "render-creative-1"})
    assert duplicate.json()[0]["id"] == queued.json()[0]["id"]
    changed = await auth_client.patch(f"/studio/projects/{project_id}/creative/{job_id}/plans/0", json={
        "hookText": "A new hook", "cropX": 0.25})
    assert changed.status_code == 200, changed.text
    next_preview = await auth_client.post(f"/studio/projects/{project_id}/creative/{job_id}/plans/0/preview")
    assert next_preview.json()["id"] != preview.json()["id"]
    async with SessionMaker() as session:
        row = await session.get(StudioOutput, next_preview.json()["id"])
        row.status = StudioOutputStatus.ready
        row.approved = True
        await session.commit()
    rerender = await auth_client.post(f"/studio/projects/{project_id}/creative/render", json={"jobId": job_id, "indexes": [0]},
                                      headers={"Idempotency-Key": "render-creative-2"})
    assert rerender.status_code == 200, rerender.text
    assert rerender.json()[0]["id"] != queued.json()[0]["id"]
    assert (await auth_client.get(f"/studio/projects/{project_id}/creative/performance")).json() == []


@pytest.mark.real_ffmpeg
async def test_creative_renders_reviewed_segments_from_original(auth_client, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "role", "api")
    source = tmp_path / "source.mp4"
    subprocess.run([ffmpeg_bin(), "-f", "lavfi", "-i", "color=c=blue:s=320x568:r=30:d=19",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=19",
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest",
                    "-y", str(source)], check=True, capture_output=True, timeout=60)
    uploaded = await auth_client.post("/studio/assets/upload", files={
        "file": ("source.mp4", source.read_bytes(), "video/mp4")})
    assert uploaded.status_code == 201, uploaded.text
    asset_id = uploaded.json()["id"]
    created = await auth_client.post("/studio/projects", json={"name": "Creative render", "assetIds": [asset_id]})
    project_id = created.json()["id"]
    async with SessionMaker() as session:
        project = await session.get(StudioProject, uuid.UUID(project_id))
        project.output_count = 1
        output = StudioOutput(project_id=project.id, variant_number=1, kind="final", generation_seed=42,
                              metadata_json={"creative": {
                                  "assetId": asset_id, "index": 0, "strategy": "STORY",
                                  "segments": [{"start": 1, "end": 17}], "hookText": "A real hook",
                                  "ctaText": "", "text": "A complete story", "subtitles": False,
                                  "fitMode": "cover", "bannerMode": "NO_BANNER"}})
        session.add(output)
        await session.commit()
        output_id = output.id
    await studio_render._render_one(output_id)
    result = (await auth_client.get(f"/studio/outputs/{output_id}")).json()
    assert result["status"] == "ready", result
    assert result["videoId"] is not None
    assert result["metadataJson"]["segments"] == [{"assetId": asset_id, "start": 1.0, "duration": 16.0}]
    assert 15.5 <= result["durationMs"] / 1000 <= 16.5
    performance = await auth_client.get(f"/studio/projects/{project_id}/creative/performance")
    assert performance.status_code == 200, performance.text
    assert performance.json()[0]["views"] is None
