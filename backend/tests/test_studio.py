"""Studio foundation: drafts and reusable media must remain owner-scoped."""

import httpx
import pytest
import subprocess
import uuid
from pathlib import Path
from httpx import ASGITransport

from app.main import app
from app.api.routes import studio
from app.services.ffmpeg import MediaInfo
from app.services.ffmpeg import ffmpeg_bin
from app.services import studio_render
from app.services import composer
from app.services import studio_media
from app.core.config import settings


@pytest.fixture
def probe_video(monkeypatch):
    async def probe(_path):
        return MediaInfo(duration=12.5, width=1080, height=1920, fps=30, video_codec="h264")
    monkeypatch.setattr(studio.ff, "probe", probe)


async def test_asset_can_be_reused_by_projects_without_copying(auth_client, probe_video):
    uploaded = await auth_client.post(
        "/studio/assets/upload", files={"file": ("hook.mp4", b"video-data", "video/mp4")},
    )
    assert uploaded.status_code == 201, uploaded.text
    asset = uploaded.json()
    assert asset["durationMs"] == 12500
    assert asset["sizeBytes"] == len(b"video-data")

    first = await auth_client.post(
        "/studio/projects", json={"name": "Первый", "creationMode": "batch", "assetIds": [asset["id"]]},
    )
    second = await auth_client.post(
        "/studio/projects", json={"name": "Второй", "assetIds": [asset["id"]]},
    )
    assert first.status_code == second.status_code == 201
    assert first.json()["status"] == "draft"
    assert first.json()["assetIds"] == [asset["id"]]
    assert second.json()["assetIds"] == [asset["id"]]

    in_use = await auth_client.delete(f"/studio/assets/{asset['id']}")
    assert in_use.status_code == 409
    assert in_use.json()["code"] == "ASSET_IN_USE"

    changed = await auth_client.patch(
        f"/studio/projects/{first.json()['id']}", json={"assetIds": [], "name": "Первый обновлён"},
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["assetIds"] == []
    assert (await auth_client.delete(f"/studio/projects/{first.json()['id']}")).status_code == 204
    assert (await auth_client.get(f"/studio/projects/{second.json()['id']}")).json()["assetIds"] == [asset["id"]]
    file = await auth_client.get(f"/studio/assets/{asset['id']}/file")
    assert file.status_code == 200
    assert file.content == b"video-data"

    assert (await auth_client.patch(f"/studio/projects/{second.json()['id']}", json={"assetIds": []})).status_code == 200
    assert (await auth_client.delete(f"/studio/assets/{asset['id']}")).status_code == 204


async def test_preview_rejects_enabled_voiceover_without_text(auth_client, probe_video):
    uploaded = await auth_client.post(
        "/studio/assets/upload", files={"file": ("scene.mp4", b"video-data", "video/mp4")},
    )
    assert uploaded.status_code == 201, uploaded.text
    asset_id = uploaded.json()["id"]
    project = await auth_client.post("/studio/projects", json={
        "name": "Озвучка", "assetIds": [asset_id], "settingsJson": {
            "blocks": [{"type": "video", "name": "Сцена", "sourceIds": [asset_id],
                        "durationMin": 3, "durationMax": 4}],
            "audio": {"voiceoverEnabled": True, "voiceoverText": "   "},
        },
    })
    assert project.status_code == 201, project.text
    project_id = project.json()["id"]
    report = await auth_client.get(f"/studio/projects/{project_id}/validate")
    assert "Введите текст озвучки" in report.json()["errors"][0]
    preview = await auth_client.post(f"/studio/projects/{project_id}/preview", json={"count": 3})
    assert preview.status_code == 422, preview.text
    assert preview.json()["code"] == "VOICEOVER_TEXT_REQUIRED"
    assert (await auth_client.get(f"/studio/projects/{project_id}/outputs")).json() == []

    from app.db.base import SessionMaker
    from app.db.models import StudioOutput, StudioOutputStatus

    async with SessionMaker() as session:
        failed = StudioOutput(project_id=uuid.UUID(project_id), variant_number=1,
                              kind="preview", status=StudioOutputStatus.failed,
                              error_message="Не удалось создать озвучку", generation_seed=1,
                              metadata_json={})
        session.add(failed)
        await session.commit()
        failed_id = failed.id
    retry = await auth_client.post(f"/studio/outputs/{failed_id}/retry")
    retry_all = await auth_client.post(f"/studio/projects/{project_id}/retry-failed")
    assert retry.status_code == retry_all.status_code == 422
    assert retry.json()["code"] == retry_all.json()["code"] == "VOICEOVER_TEXT_REQUIRED"
    assert (await auth_client.get(f"/studio/outputs/{failed_id}")).json()["status"] == "failed"


async def test_other_user_cannot_read_or_attach_assets(auth_client, probe_video):
    uploaded = await auth_client.post(
        "/studio/assets/upload", files={"file": ("secret.mp4", b"private", "video/mp4")},
    )
    asset_id = uploaded.json()["id"]
    project = await auth_client.post("/studio/projects", json={"name": "Приватный", "assetIds": [asset_id]})
    project_id = project.json()["id"]

    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test/api") as other:
        registered = await other.post(
            "/auth/register", json={"name": "Другой", "email": "other-studio@example.com", "password": "secret123"},
        )
        assert registered.status_code == 201
        assert (await other.get("/studio/assets")).json() == []
        assert (await other.get(f"/studio/assets/{asset_id}")).status_code == 404
        assert (await other.get(f"/studio/assets/{asset_id}/file")).status_code == 404
        assert (await other.get(f"/studio/projects/{project_id}")).status_code == 404
        attach = await other.post("/studio/projects", json={"name": "Чужой", "assetIds": [asset_id]})
    assert attach.status_code == 404


async def test_auto_structure_waits_for_scenes_and_previews_choose_different_scenes(auth_client, probe_video):
    uploaded = await auth_client.post(
        "/studio/assets/upload", files={"file": ("movie.mp4", b"video-data", "video/mp4")},
    )
    asset_id = uploaded.json()["id"]
    project = await auth_client.post("/studio/projects", json={"name": "Сцены", "assetIds": [asset_id]})
    project_id = project.json()["id"]
    pending = await auth_client.post(f"/studio/projects/{project_id}/auto-structure")
    assert pending.status_code == 422
    assert pending.json()["code"] == "SCENES_NOT_READY"

    from app.db.base import SessionMaker
    from app.db.models import MediaAsset, SceneDetectionResult

    async with SessionMaker() as session:
        asset = await session.get(MediaAsset, uuid.UUID(asset_id))
        asset.metadata_json = {**(asset.metadata_json or {}), "sceneDetectionStatus": "ready"}
        session.add(SceneDetectionResult(asset_id=asset.id, scenes_json=[
            {"start": start, "end": start + 3, "duration": 3, "score": 0.8}
            for start in (0, 3, 6, 9)
        ], algorithm="test"))
        await session.commit()

        proposed = await auth_client.post(f"/studio/projects/{project_id}/auto-structure")
        assert proposed.status_code == 200, proposed.text
        blocks = proposed.json()["blocks"]
        assert len(blocks) == 4
        assert all(block["sceneDetection"] and block["randomFragment"] and "trimStart" not in block
                   for block in blocks)
        configured = await auth_client.patch(f"/studio/projects/{project_id}", json={
            "settingsJson": {"blocks": blocks},
        })
        assert configured.status_code == 200, configured.text
        report = await auth_client.get(f"/studio/projects/{project_id}/validate")
        assert "Исходников мало — варианты могут повторяться" not in report.json()["warnings"]

        first_scenes = []
        for variant in (1, 2, 3):
            _, segments = await studio_render._plan(
                session, {"blocks": blocks}, [asset], seed=variant * 101,
                variant_number=variant, project_seed=uuid.UUID(project_id).int,
            )
            scene_indexes = [int(segment["start"] // 3) for segment in segments]
            assert len(set(scene_indexes)) == 4
            first_scenes.append(scene_indexes[0])
        assert len(set(first_scenes)) == 3


async def test_upload_rejects_wrong_file_and_project_filter(auth_client, probe_video):
    bad = await auth_client.post(
        "/studio/assets/upload", files={"file": ("photo.png", b"not-image", "image/png")},
    )
    assert bad.status_code == 422
    assert bad.json()["code"] == "INVALID_MEDIA"
    assert (await auth_client.get("/studio/assets")).json() == []

    uploaded = await auth_client.post(
        "/studio/assets/upload", files={"file": ("scene.mp4", b"video", "video/mp4")},
    )
    asset_id = uploaded.json()["id"]
    project = await auth_client.post("/studio/projects", json={"name": "Мой проект"})
    project_id = project.json()["id"]
    assert (await auth_client.get(f"/studio/assets?projectId={project_id}")).json() == []
    assert (await auth_client.patch(f"/studio/projects/{project_id}", json={"assetIds": [asset_id]})).status_code == 200
    assert [asset["id"] for asset in (await auth_client.get(f"/studio/assets?projectId={project_id}")).json()] == [asset_id]
    assert (await auth_client.get("/studio/projects?status=draft")).json()["total"] == 1


async def test_image_audio_categories_and_tags(auth_client, monkeypatch):
    async def probe(path):
        if str(path).endswith("banner.webp"):
            return MediaInfo(width=1200, height=500, video_codec="webp")
        return MediaInfo(duration=3, audio_codec="mp3")
    monkeypatch.setattr(studio.ff, "probe", probe)

    banner = await auth_client.post(
        "/studio/assets/upload", data={"type": "banner"},
        files={"file": ("banner.webp", b"image", "image/webp")},
    )
    music = await auth_client.post(
        "/studio/assets/upload", data={"type": "music"},
        files={"file": ("theme.mp3", b"audio", "audio/mpeg")},
    )
    assert banner.status_code == music.status_code == 201
    assert banner.json()["width"] == 1200
    assert music.json()["durationMs"] == 3000
    tagged = await auth_client.patch(
        f"/studio/assets/{banner.json()['id']}", json={"tags": ["CTA", "travel"]},
    )
    assert tagged.status_code == 200
    assert tagged.json()["tags"] == ["CTA", "travel"]
    wrong_type = await auth_client.patch(
        f"/studio/assets/{banner.json()['id']}", json={"type": "music"},
    )
    assert wrong_type.status_code == 422


async def test_recipe_crud_is_user_scoped(auth_client):
    created = await auth_client.post("/studio/recipes", json={
        "name": "Hook + CTA", "structureJson": {"blocks": [{"type": "video", "name": "Hook"}]},
    })
    assert created.status_code == 201, created.text
    recipe_id = created.json()["id"]
    assert (await auth_client.get(f"/studio/recipes/{recipe_id}")).json()["structureJson"]["blocks"][0]["name"] == "Hook"
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test/api") as other:
        assert (await other.post("/auth/register", json={"name": "Other", "email": "recipe-other@example.com", "password": "secret123"})).status_code == 201
        assert (await other.get(f"/studio/recipes/{recipe_id}")).status_code == 404
        assert (await other.delete(f"/studio/recipes/{recipe_id}")).status_code == 404
    project = await auth_client.post("/studio/projects", json={"name": "По шаблону", "recipeId": recipe_id})
    assert project.status_code == 201 and project.json()["recipeId"] == recipe_id
    assert (await auth_client.delete(f"/studio/recipes/{recipe_id}")).status_code == 409
    assert (await auth_client.delete(f"/studio/projects/{project.json()['id']}")).status_code == 204
    assert (await auth_client.delete(f"/studio/recipes/{recipe_id}")).status_code == 204


@pytest.mark.real_ffmpeg
async def test_preview_renders_and_links_ready_video(auth_client, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "role", "api")
    clip = Path(tmp_path) / "clip.mp4"
    subprocess.run([
        ffmpeg_bin(), "-f", "lavfi", "-i", "color=c=blue:s=320x568:r=30:d=4",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-y", str(clip),
    ], capture_output=True, check=True, timeout=30)
    uploaded = await auth_client.post("/studio/assets/upload", files={"file": ("clip.mp4", clip.read_bytes(), "video/mp4")})
    assert uploaded.status_code == 201, uploaded.text
    asset_id = uploaded.json()["id"]
    scenes = await studio_render.detect_scenes(uuid.UUID(asset_id))
    assert scenes and scenes[0]["start"] == 0
    banner = Path(tmp_path) / "banner.png"
    subprocess.run([ffmpeg_bin(), "-f", "lavfi", "-i", "color=c=yellow:s=300x100:d=1", "-frames:v", "1", "-y", str(banner)],
                   capture_output=True, check=True, timeout=30)
    image = await auth_client.post("/studio/assets/upload", data={"type": "banner"},
                                   files={"file": ("banner.png", banner.read_bytes(), "image/png")})
    assert image.status_code == 201, image.text
    banner_id = image.json()["id"]
    voice = Path(tmp_path) / "voice.wav"
    subprocess.run([ffmpeg_bin(), "-f", "lavfi", "-i", "sine=frequency=440:duration=4", "-y", str(voice)],
                   capture_output=True, check=True, timeout=30)
    music = await auth_client.post("/studio/assets/upload", data={"type": "music"},
                                   files={"file": ("music.wav", voice.read_bytes(), "audio/wav")})
    assert music.status_code == 201, music.text
    async def fake_speech(_text, _voice_id, output_path):
        import shutil
        shutil.copyfile(voice, output_path)
        return output_path
    monkeypatch.setattr(studio_media, "synthesize_speech", fake_speech)
    async def fake_voice(_audio, _workdir):
        raise AssertionError("cached voiceover should be reused")
    monkeypatch.setattr(composer, "_make_voiceover", fake_voice)
    created = await auth_client.post("/studio/projects", json={"name": "Preview test", "assetIds": [asset_id, banner_id, music.json()["id"]]})
    project_id = created.json()["id"]
    proposed = await auth_client.post(f"/studio/projects/{project_id}/auto-structure")
    assert proposed.status_code == 200 and proposed.json()["blocks"][0]["sourceIds"] == [asset_id]
    voice_job = await auth_client.post(f"/studio/projects/{project_id}/voiceover", json={
        "text": "Test voice", "voiceId": "ru_male_1", "speed": 1.1, "pitch": 1, "volume": 0.8,
    })
    assert voice_job.status_code == 202, voice_job.text
    await studio_media.run_media_job(voice_job.json()["id"])
    voice_result = (await auth_client.get(f"/studio/jobs/{voice_job.json()['id']}")).json()
    assert voice_result["status"] == "ready", voice_result
    assert (await auth_client.get(voice_result["fileUrl"].removeprefix("/api"))).status_code == 200
    monkeypatch.setattr(studio_media, "subtitles_available", lambda: True)
    monkeypatch.setattr(studio_media, "source_timings", lambda _path: [
        {"word": "Hello", "start": 0.2, "end": 0.7}, {"word": "Studio", "start": 0.7, "end": 1.3},
    ])
    transcript = await auth_client.post(f"/studio/assets/{asset_id}/transcribe")
    assert transcript.status_code == 202
    await studio_media.run_media_job(transcript.json()["id"])
    segments = (await auth_client.get(f"/studio/jobs/{transcript.json()['id']}")).json()["resultJson"]["segments"]
    assert segments[0]["text"] == "Hello Studio"
    configured = await auth_client.patch(f"/studio/projects/{project_id}", json={
        "settingsJson": {"blocks": [{"type": "video", "name": "Scene", "durationMin": 3.2,
                                     "durationMax": 3.2, "sourceIds": [asset_id], "sceneDetection": True}],
                         "audio": {"voiceoverEnabled": True, "voiceoverText": "Test", "voiceoverAssetId": voice_result["resultJson"]["assetId"],
                                   "musicAssetId": music.json()["id"], "musicVolume": 0.3,
                                   "duckedMusicVolume": 0.12, "subtitlesEnabled": True, "subtitleSegments": segments},
                         "overlays": [{"type": "image", "assetId": banner_id, "zone": "top-center",
                                                     "sizePct": 30, "startSec": 0.5, "endSec": 2.5},
                                                    {"type": "corner", "text": "Preview", "zone": "center",
                                                     "startSec": 0.5, "endSec": 2.5}]}
    })
    assert configured.status_code == 200, configured.text
    preview = await auth_client.post(f"/studio/projects/{project_id}/preview", json={"count": 1})
    assert preview.status_code == 200, preview.text
    output_id = preview.json()[0]["id"]
    await studio_render._render_one(output_id)
    result = await auth_client.get(f"/studio/outputs/{output_id}")
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "ready", result.json()
    assert result.json()["videoId"] is not None
    assert (await auth_client.get(f"/studio/outputs/{output_id}/file")).status_code == 200
    assert (await auth_client.get(f"/studio/outputs/{output_id}/thumbnail")).status_code == 200
    archive = await auth_client.post("/studio/outputs/download", json={"outputIds": [output_id]})
    assert archive.status_code == 200 and archive.content[:2] == b"PK"
    copied = await auth_client.post("/studio/outputs/to-media", json={"outputIds": [output_id]})
    assert copied.status_code == 200, copied.text
    assert copied.json()[0]["metadataJson"]["studioOutputId"] == output_id
    blocked = await auth_client.post(f"/studio/projects/{project_id}/generate", json={"count": 1})
    assert blocked.status_code == 409
    assert (await auth_client.post(f"/studio/outputs/{output_id}/approve")).status_code == 200
    queued = await auth_client.post(f"/studio/projects/{project_id}/generate", json={"count": 1})
    assert queued.status_code == 200, queued.text
    assert queued.json()[0]["generationSeed"] != result.json()["generationSeed"]
    changed_sources = await auth_client.patch(f"/studio/projects/{project_id}", json={
        "assetIds": [asset_id, music.json()["id"]],
    })
    assert changed_sources.status_code == 200, changed_sources.text
    assert (await auth_client.get(f"/studio/outputs/{output_id}")).json()["approved"] is False
    # Studio and Projects deliberately share deletion for unposted outputs.
    # Delete only after checking the render, export and source invalidation.
    assert (await auth_client.delete(f"/projects/{result.json()['videoId']}")).status_code == 204
    assert (await auth_client.get(f"/studio/outputs/{output_id}/file")).status_code == 404
    assert (await auth_client.get(f"/studio/assets/{copied.json()[0]['id']}")).status_code == 200
