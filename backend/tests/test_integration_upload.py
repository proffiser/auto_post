"""An external uploader can add videos, but cannot act as a site user."""

import httpx
import pytest
from httpx import ASGITransport

from app.core.config import settings
from app.main import app
from app.services import ffmpeg as ff
from app.services import studio_import


@pytest.fixture
def video_probe(monkeypatch):
    async def probe(_path):
        return ff.MediaInfo(duration=12.5, width=1080, height=1920, fps=30, video_codec="h264")

    async def thumbnail(_asset):
        return None

    monkeypatch.setattr(studio_import.ff, "probe", probe)
    monkeypatch.setattr("app.api.routes.studio.create_thumbnail", thumbnail)


@pytest.mark.asyncio
async def test_scoped_key_upload_replay_and_revocation(auth_client, video_probe) -> None:
    project = await auth_client.post("/studio/projects", json={"name": "External videos"})
    assert project.status_code == 201, project.text
    project_id = project.json()["id"]
    created = await auth_client.post("/integrations/upload-keys", json={
        "name": "Partner software", "projectId": project_id,
    })
    assert created.status_code == 201, created.text
    key = created.json()["token"]
    key_id = created.json()["id"]
    assert key.startswith("ascu_")
    assert "token" not in (await auth_client.get("/integrations/upload-keys")).json()[0]

    headers = {"Authorization": f"Bearer {key}", "Idempotency-Key": "partner-video-123"}
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test/api") as external:
        first = await external.post("/integrations/videos", headers=headers,
                                    files={"file": ("clip.mp4", b"video-data", "video/mp4")})
        assert first.status_code == 201, first.text
        asset_id = first.json()["assetId"]
        replay = await external.post("/integrations/videos", headers=headers,
                                     files={"file": ("clip.mp4", b"video-data", "video/mp4")})
        assert replay.status_code == 201 and replay.json()["assetId"] == asset_id
        changed = await external.post("/integrations/videos", headers=headers,
                                      files={"file": ("different.mp4", b"video-data", "video/mp4")})
        assert changed.status_code == 409
        assert (await external.get("/studio/assets")).status_code == 401
        assert (await external.post("/integrations/videos", headers={
            "Idempotency-Key": "another"}, files={"file": ("clip.mp4", b"video-data", "video/mp4")}
        )).status_code == 401

        linked = await auth_client.get("/studio/assets", params={"projectId": project_id})
        assert [row["id"] for row in linked.json()] == [asset_id]
        assert (await auth_client.delete(f"/integrations/upload-keys/{key_id}")).status_code == 204
        denied = await external.post("/integrations/videos", headers={
            "Authorization": f"Bearer {key}", "Idempotency-Key": "after-revocation",
        }, files={"file": ("clip.mp4", b"video-data", "video/mp4")})
        assert denied.status_code == 401


@pytest.mark.asyncio
async def test_daily_quota_and_user_isolation(auth_client, video_probe, monkeypatch) -> None:
    monkeypatch.setattr(settings, "integration_uploads_per_day", 1)
    created = await auth_client.post("/integrations/upload-keys", json={"name": "Single uploader"})
    key = created.json()["token"]
    headers = {"Authorization": f"Bearer {key}", "Idempotency-Key": "one"}
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test/api") as external:
        first = await external.post("/integrations/videos", headers=headers,
                                    files={"file": ("one.mp4", b"video-data", "video/mp4")})
        assert first.status_code == 201, first.text
        again = await external.post("/integrations/videos", headers={
            **headers, "Idempotency-Key": "two",
        }, files={"file": ("two.mp4", b"video-data", "video/mp4")})
        assert again.status_code == 429 and again.json()["code"] == "UPLOAD_QUOTA_EXCEEDED"

    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test/api") as other:
        registered = await other.post("/auth/register", json={
            "name": "Other", "email": "other-uploader@example.com", "password": "secret123",
        })
        assert registered.status_code == 201
        assert (await other.get("/integrations/upload-keys")).json() == []
        assert (await other.delete(f"/integrations/upload-keys/{created.json()['id']}")).status_code == 404
        assert (await other.get(f"/studio/assets/{first.json()['assetId']}")).status_code == 404
