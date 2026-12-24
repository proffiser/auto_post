"""Import jobs keep media owner-scoped and reject unsafe URL destinations."""

import pytest
import os
import time
import uuid

from app.api.routes import studio_imports
from app.core.config import settings
from app.services import studio_import, studio_import_http


def test_url_import_rejects_private_hosts_and_schemes():
    for url in (
        "http://127.0.0.1/video.mp4", "http://[::1]/video.mp4",
        "http://169.254.169.254/latest/meta-data/video.mp4",
        "http://10.0.0.1/video.mp4", "file:///etc/passwd",
        "http://localhost/video.mp4",
    ):
        with pytest.raises(studio_import_http.ImportDownloadError):
            studio_import_http._target(url)


@pytest.mark.parametrize("url", [
    "https://www.youtube.com/watch?v=abc123",
    "https://m.youtube.com/shorts/abc123",
    "https://youtu.be/abc123",
    "https://www.youtube-nocookie.com/embed/abc123",
])
def test_youtube_pages_get_specific_import_error_without_network(url, monkeypatch):
    monkeypatch.setattr(studio_import_http, "_public_address", lambda *_args: pytest.fail("Unexpected DNS lookup"))
    with pytest.raises(studio_import_http.ImportDownloadError) as exc:
        studio_import_http._target(url)
    assert exc.value.code == "YOUTUBE_LINK_UNSUPPORTED"


def test_redirect_target_is_revalidated(monkeypatch):
    class Redirect:
        status = 302

        def getheader(self, name):
            return "http://127.0.0.1/secret.mp4" if name == "Location" else None

    class Connection:
        def __init__(self, *_args):
            pass

        def request(self, *_args, **_kwargs):
            pass

        def getresponse(self):
            return Redirect()

        def close(self):
            pass

    original_resolve = studio_import_http._public_address
    monkeypatch.setattr(studio_import_http, "_public_address",
                        lambda host, port: "93.184.215.14" if host == "example.com" else original_resolve(host, port))
    monkeypatch.setattr(studio_import_http, "_PinnedHTTP", Connection)
    with pytest.raises(studio_import_http.ImportDownloadError) as exc:
        studio_import_http.open_media("http://example.com/video.mp4")
    assert exc.value.code == "PRIVATE_ADDRESS"


async def test_url_import_idempotency_and_library_reuse(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "role", "api")
    monkeypatch.setattr(studio_imports, "inspect_url", lambda _url: {
        "filename": "source.mp4", "family": "video", "contentType": "video/mp4",
        "bytesTotal": 1000, "host": "cdn.example.com",
    })
    project = await auth_client.post("/studio/projects", json={"name": "Импорт"})
    project_id = project.json()["id"]
    payload = {"url": "https://cdn.example.com/source.mp4", "projectId": project_id,
               "idempotencyKey": "same-request-1", "rightsConfirmed": True}
    first = await auth_client.post("/studio/imports/url", json=payload)
    repeated = await auth_client.post("/studio/imports/url", json=payload)
    assert first.status_code == repeated.status_code == 202
    assert first.json()["id"] == repeated.json()["id"]
    assert first.json()["status"] == "queued"
    filtered = await auth_client.get(f"/studio/imports?project_id={project_id}&status=queued&source_type=direct_url")
    assert [row["id"] for row in filtered.json()] == [first.json()["id"]]
    assert (await auth_client.get(f"/studio/imports/{first.json()['id']}")).status_code == 200
    assert (await auth_client.post(f"/studio/imports/{first.json()['id']}/cancel")).json()["status"] == "cancelled"

    uploaded = await auth_client.post(
        "/studio/assets/upload", files={"file": ("photo.png", b"\x89PNG\r\n\x1a\n", "image/png")},
    )
    # ffprobe rejects the incomplete image: library import must use a valid stored asset.
    assert uploaded.status_code == 422
    from app.services.ffmpeg import MediaInfo
    from app.api.routes import studio

    async def probe(_path):
        return MediaInfo(duration=3, audio_codec="mp3")

    monkeypatch.setattr(studio.ff, "probe", probe)
    audio = await auth_client.post(
        "/studio/assets/upload", files={"file": ("voice.mp3", b"ID3test", "audio/mpeg")},
    )
    assert audio.status_code == 201, audio.text
    asset_id = audio.json()["id"]
    linked = await auth_client.post(f"/studio/projects/{project_id}/assets", json={"assetIds": [asset_id]})
    assert linked.status_code == 200, linked.text
    assert linked.json()[0]["mediaAssetId"] == asset_id
    assert (await auth_client.get(f"/studio/projects/{project_id}")).json()["assetIds"] == [asset_id]
    assert (await auth_client.post("/studio/imports/library", json={
        "projectId": project_id, "assetIds": [asset_id],
    })).json() == []


async def test_url_import_download_creates_ready_asset(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "role", "api")
    monkeypatch.setattr(studio_imports, "inspect_url", lambda _url: {
        "filename": "remote.mp3", "family": "audio", "contentType": "audio/mpeg",
        "bytesTotal": 9, "host": "cdn.example.com",
    })

    def download(_url, target, _cancelled, progress):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"ID3sample")
        progress(9, 9)
        return {"filename": "remote.mp3", "family": "audio", "contentType": "audio/mpeg",
                "bytesTotal": 9, "bytesDownloaded": 9, "host": "cdn.example.com"}

    from app.services.ffmpeg import MediaInfo

    async def probe(_path):
        return MediaInfo(duration=3, audio_codec="mp3")

    monkeypatch.setattr(studio_import, "download_url", download)
    monkeypatch.setattr(studio_import.ff, "probe", probe)
    created = await auth_client.post("/studio/imports/url", json={
        "url": "https://cdn.example.com/remote.mp3", "idempotencyKey": "download-once",
        "rightsConfirmed": True,
    })
    assert created.status_code == 202, created.text
    identifier = created.json()["id"]
    await studio_import.run_import_job(identifier)
    job = (await auth_client.get(f"/studio/imports/{identifier}")).json()
    assert job["status"] == "ready"
    assert job["bytesDownloaded"] == 9
    assert job["mediaAssetId"]
    asset = (await auth_client.get(f"/studio/assets/{job['mediaAssetId']}")).json()
    assert asset["status"] == "ready"
    assert asset["durationMs"] == 3000
    assert (await auth_client.get(f"/studio/assets/{job['mediaAssetId']}/file")).content == b"ID3sample"
    await studio_import.run_import_job(identifier)
    assert len((await auth_client.get("/studio/assets")).json()) == 1


async def test_project_can_disable_expensive_auto_analysis(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "role", "api")
    from app.services.ffmpeg import MediaInfo

    async def probe(_path):
        return MediaInfo(duration=12, width=1920, height=1080, video_codec="h264")

    monkeypatch.setattr(studio_import.ff, "probe", probe)
    project = await auth_client.post("/studio/projects", json={
        "name": "Без анализа", "settingsJson": {"importAnalysis": {
            "thumbnail": False, "scenes": False, "transcription": False,
        }},
    })
    project_id = project.json()["id"]
    uploaded = await auth_client.post("/studio/assets/upload", data={"projectId": project_id},
                                      files={"file": ("long.mp4", b"not-magic-video", "video/mp4")})
    assert uploaded.status_code == 201, uploaded.text
    asset = uploaded.json()
    assert asset["thumbnailUrl"] is None
    assert asset["metadataJson"].get("sceneDetectionStatus") is None
    assert (await auth_client.get(f"/studio/assets/{asset['id']}/scenes")).json()["status"] == "idle"


async def test_stale_import_parts_are_removed():
    from app.services.storage import storage

    path = storage.path(f"studio/imports/temp/{uuid.uuid4()}.part")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"partial")
    old = time.time() - 25 * 3600
    os.utime(path, (old, old))
    assert await studio_import.cleanup_import_temp() >= 1
    assert not path.exists()


async def test_enabled_transcription_is_queued_after_import(auth_client, monkeypatch):
    from sqlalchemy import select
    from app.db.base import SessionMaker
    from app.db.models import StudioMediaJob
    from app.services.ffmpeg import MediaInfo

    monkeypatch.setattr(settings, "role", "api")

    async def probe(_path):
        return MediaInfo(duration=3, audio_codec="mp3")

    monkeypatch.setattr(studio_import.ff, "probe", probe)
    project = await auth_client.post("/studio/projects", json={
        "name": "С расшифровкой", "settingsJson": {"importAnalysis": {
            "thumbnail": False, "scenes": False, "transcription": True,
        }},
    })
    uploaded = await auth_client.post("/studio/assets/upload", data={"projectId": project.json()["id"]},
                                      files={"file": ("speech.mp3", b"ID3speech", "audio/mpeg")})
    assert uploaded.status_code == 201, uploaded.text
    async with SessionMaker() as session:
        jobs = list(await session.scalars(select(StudioMediaJob).where(
            StudioMediaJob.asset_id == uuid.UUID(uploaded.json()["id"]))))
    assert len(jobs) == 1
    assert jobs[0].kind == "transcript" and jobs[0].status == "queued"
