"""A long source yields separate chronological clips, with owner-scoped rendering."""

import uuid
import subprocess
import sys
import types

from app.core.config import settings

import pytest

from app.db.base import SessionMaker
from app.db.models import StudioMediaJob, StudioOutput, StudioProject, Video
from app.services.ffmpeg import MediaInfo
from app.services.ffmpeg import ffmpeg_bin
from app.services import ffmpeg as ff
from app.services import studio_render
from app.services.storage import storage
from app.services.studio_smart_cut import propose_clips
from app.services.subtitles import source_timings


@pytest.fixture
def probe_video(monkeypatch):
    from app.api.routes import studio

    async def probe(_path):
        return MediaInfo(duration=12.5, width=1080, height=1920, fps=30, video_codec="h264")

    monkeypatch.setattr(studio.ff, "probe", probe)


def test_candidates_keep_complete_sentences_and_do_not_overlap():
    words = []
    for episode in range(3):
        base = episode * 40
        for sentence in range(8):
            for part, token in enumerate(("Начало", "важного", "разговора", "завершено.")):
                start = base + sentence * 3.5 + part * 0.7
                words.append({"start": start, "end": start + 0.5, "word": token})
    clips = propose_clips(words, [], 120, count=3, min_seconds=20, max_seconds=32)
    assert len(clips) == 3
    assert [clip["index"] for clip in clips] == [0, 1, 2]
    assert all(clips[i]["end"] <= clips[i + 1]["start"] for i in range(2))
    assert all(20 <= clip["end"] - clip["start"] <= 32 for clip in clips)
    assert all(clip["text"].endswith("завершено.") for clip in clips)
    assert [round(clip["start"] / 40) for clip in clips] == [0, 1, 2]


def test_strict_transcript_reports_decoder_failure(monkeypatch, tmp_path):
    class BrokenModel:
        def transcribe(self, *_args, **_kwargs):
            raise TypeError("decoder failed")

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(
        WhisperModel=lambda *_args, **_kwargs: BrokenModel()))
    with pytest.raises(TypeError, match="decoder failed"):
        source_timings(tmp_path / "clip.mp4", strict=True)
    assert source_timings(tmp_path / "clip.mp4") == []


def test_whisper_decoder_dependencies_are_compatible(tmp_path):
    import av
    import faster_whisper  # noqa: F401 — verifies transitive imports such as requests

    try:
        av.open(str(tmp_path / "missing.wav"), mode="r", metadata_errors="ignore")
    except TypeError as exc:
        pytest.fail(f"PyAV is incompatible with faster-whisper: {exc}")
    except Exception:
        pass  # The file is intentionally absent; only the API signature matters.


async def test_smart_cut_queues_exact_reviewed_intervals(auth_client, probe_video, monkeypatch):
    from app.api.routes import studio

    async def no_enqueue(*_args, **_kwargs):
        return True

    monkeypatch.setattr(studio, "enqueue", no_enqueue)
    uploaded = await auth_client.post(
        "/studio/assets/upload", files={"file": ("long.mp4", b"video-data", "video/mp4")})
    assert uploaded.status_code == 201, uploaded.text
    asset_id = uploaded.json()["id"]
    created = await auth_client.post("/studio/projects", json={"name": "Клипы", "assetIds": [asset_id]})
    project_id = created.json()["id"]

    start = await auth_client.post(f"/studio/projects/{project_id}/smart-cut", json={
        "assetId": asset_id, "count": 1, "minSeconds": 10, "maxSeconds": 11})
    assert start.status_code == 202, start.text
    job_id = start.json()["id"]
    again = await auth_client.post(f"/studio/projects/{project_id}/smart-cut", json={
        "assetId": asset_id, "count": 1, "minSeconds": 10, "maxSeconds": 11})
    assert again.json()["id"] == job_id

    async with SessionMaker() as session:
        job = await session.get(StudioMediaJob, uuid.UUID(job_id))
        job.status = "ready"
        job.result_json = {"assetId": asset_id, "duration": 12.5, "clips": [
            {"index": 0, "start": 0.5, "end": 11.0, "text": "Законченный эпизод.",
             "sentences": [{"start": 0.2, "end": 10.2, "text": "Законченный эпизод."}]}]}
        await session.commit()

    bad = await auth_client.post(f"/studio/projects/{project_id}/smart-cut/render", json={
        "jobId": job_id, "clips": [{"index": 0, "start": 0.5, "end": 20}]})
    assert bad.status_code == 422
    queued = await auth_client.post(f"/studio/projects/{project_id}/smart-cut/render", json={
        "jobId": job_id, "clips": [{"index": 0, "start": 0.5, "end": 11}], "subtitles": True})
    assert queued.status_code == 200, queued.text
    output = queued.json()[0]
    assert output["status"] == "queued"
    assert output["metadataJson"]["smartCut"]["start"] == 0.5
    assert output["metadataJson"]["smartCut"]["end"] == 11.0
    assert output["metadataJson"]["smartCut"]["subtitles"] is True
    assert output["metadataJson"]["smartCut"]["fitMode"] == "cover"
    assert (await auth_client.get(f"/studio/projects/{project_id}/smart-cut")).json()["id"] == job_id
    duplicate = await auth_client.post(f"/studio/projects/{project_id}/smart-cut/render", json={
        "jobId": job_id, "clips": [{"index": 0, "start": 0.5, "end": 11}]})
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "CLIP_ALREADY_CREATED"


async def test_smart_cut_renders_original_source_interval(auth_client, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "role", "api")
    source = tmp_path / "long.mp4"
    subprocess.run([ffmpeg_bin(), "-f", "lavfi", "-i", "color=c=blue:s=320x568:r=30:d=12",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=12",
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest",
                    "-y", str(source)], check=True, capture_output=True, timeout=60)
    upload = await auth_client.post("/studio/assets/upload", files={
        "file": ("long.mp4", source.read_bytes(), "video/mp4")})
    assert upload.status_code == 201, upload.text
    asset_id = upload.json()["id"]
    created = await auth_client.post("/studio/projects", json={"name": "Нарезка", "assetIds": [asset_id]})
    project_id = created.json()["id"]
    async with SessionMaker() as session:
        project = await session.get(StudioProject, uuid.UUID(project_id))
        project.output_count = 1
        output = StudioOutput(project_id=project.id, variant_number=1, kind="final", generation_seed=42,
                              metadata_json={"smartCut": {"assetId": asset_id, "start": 1.0, "end": 11.0,
                                                           "text": "Episode", "subtitles": False}})
        session.add(output)
        await session.commit()
        output_id = output.id
    await studio_render._render_one(output_id)
    result = (await auth_client.get(f"/studio/outputs/{output_id}")).json()
    assert result["status"] == "ready", result
    assert result["videoId"] is not None
    async with SessionMaker() as session:
        video = await session.get(Video, result["videoId"])
        assert video.structure_json["caption"] == "Episode"
    assert result["metadataJson"]["smartCut"]["start"] == 1.0
    assert result["metadataJson"]["segments"][0]["start"] == 1.0
    assert 9.5 <= result["durationMs"] / 1000 <= 10.5
    assert (await ff.probe(storage.path(result["outputPath"]))).has_audio
