"""VMOS screen access is phone-scoped and manual control shares the task lock."""

from datetime import UTC, datetime, timedelta

import pytest

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import VmosTask
from app.services import vmos_tiktok
from app.api.routes import studio
from app.services.ffmpeg import MediaInfo


class FakeVMOS:
    restarted = False
    transferred = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def sdk_token(self, pad_code):
        assert pad_code == "PAD-LIVE"
        return "phone-scoped-test-token"

    async def screenshot(self, pad_code):
        assert pad_code == "PAD-LIVE"
        return b"\xff\xd8\xfftest-jpeg"

    async def restart_device(self, pad_code):
        assert pad_code == "PAD-LIVE"
        self.restarted = True

    async def push_video(self, pad_code, path):
        assert pad_code == "PAD-LIVE" and path.read_bytes() == b"video-data"
        return [123]

    async def wait_operation(self, ids, *, file=False, timeout=180):
        assert ids == [123] and file and timeout == 900
        self.transferred = True


@pytest.mark.asyncio
async def test_device_restart_shares_phone_lock(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "vmos_publishing_enabled", True)
    fake = FakeVMOS()
    monkeypatch.setattr(vmos_tiktok, "client", lambda: fake)
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "restart_account",
        "password": "test-password", "vmosPadCode": "PAD-LIVE", "publishVia": "browser",
    })
    account_id = created.json()["id"]
    base = f"/accounts/{account_id}/vmos"
    lease = await auth_client.post(f"{base}/live/control")
    assert lease.status_code == 200
    blocked = await auth_client.post(f"{base}/device/restart")
    assert blocked.status_code == 409
    assert fake.restarted is False
    assert (await auth_client.post(f"{base}/live/control/{lease.json()['leaseId']}/release")).status_code == 200
    started = await auth_client.post(f"{base}/device/restart")
    assert started.status_code == 202, started.text
    assert fake.restarted is True
    async with SessionMaker() as session:
        task = await session.get(VmosTask, int(started.json()["task_id"]))
        assert task.status == "success"


@pytest.mark.asyncio
async def test_device_file_transfer_uses_owned_media_asset(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "vmos_publishing_enabled", True)
    async def probe(_path):
        return MediaInfo(duration=12.5, width=1080, height=1920, fps=30, video_codec="h264")
    monkeypatch.setattr(studio.ff, "probe", probe)
    fake = FakeVMOS()
    monkeypatch.setattr(vmos_tiktok, "client", lambda: fake)
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "transfer_account",
        "password": "test-password", "vmosPadCode": "PAD-LIVE", "publishVia": "browser",
    })
    account_id = created.json()["id"]
    base = f"/accounts/{account_id}/vmos/device/files"
    missing = await auth_client.post(base, json={"assetId": "00000000-0000-0000-0000-000000000001"})
    assert missing.status_code == 404
    uploaded = await auth_client.post(
        "/studio/assets/upload", files={"file": ("clip.mp4", b"video-data", "video/mp4")},
    )
    assert uploaded.status_code == 201, uploaded.text
    started = await auth_client.post(base, json={"assetId": uploaded.json()["id"]})
    assert started.status_code == 202, started.text
    assert fake.transferred is True
    async with SessionMaker() as session:
        task = await session.get(VmosTask, int(started.json()["task_id"]))
        assert task.status == "success"


@pytest.mark.asyncio
async def test_live_screen_token_and_control_lease(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "vmos_publishing_enabled", True)
    monkeypatch.setattr(vmos_tiktok, "client", lambda: FakeVMOS())
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "live_account",
        "password": "test-password", "vmosPadCode": "PAD-LIVE", "publishVia": "vmos",
    })
    assert created.status_code == 201, created.text
    account_id = created.json()["id"]
    base = f"/accounts/{account_id}/vmos/live"

    session = await auth_client.post(f"{base}/session")
    assert session.status_code == 200, session.text
    assert session.headers["cache-control"] == "no-store"
    assert session.json()["token"] == "phone-scoped-test-token"
    assert session.json()["padCode"] == "PAD-LIVE"
    assert "secret" not in session.text.lower()

    preview = await auth_client.get(f"/accounts/{account_id}/vmos/preview")
    assert preview.status_code == 200
    assert preview.headers["content-type"] == "image/jpeg"
    assert preview.headers["cache-control"] == "no-store, private"
    assert preview.content == b"\xff\xd8\xfftest-jpeg"

    # A phone remains a device even if this account publishes by another route.
    changed = await auth_client.patch(f"/accounts/{account_id}", json={"publishVia": "browser"})
    assert changed.status_code == 200, changed.text
    assert (await auth_client.get(f"/accounts/{account_id}/vmos/preview")).status_code == 200

    assert (await auth_client.get(f"{base}/status")).json()["busy"] is False
    lease = await auth_client.post(f"{base}/control")
    assert lease.status_code == 200, lease.text
    lease_id = lease.json()["leaseId"]
    assert (await auth_client.get(f"{base}/status")).json()["busy"] is True
    blocked = await auth_client.post(f"{base}/control")
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "VMOS_DEVICE_BUSY"
    assert (await auth_client.post(f"{base}/control/{lease_id}/heartbeat")).status_code == 200
    assert (await auth_client.post(f"{base}/control/{lease_id}/release")).status_code == 200
    assert (await auth_client.get(f"{base}/status")).json()["busy"] is False


@pytest.mark.asyncio
async def test_expired_live_control_does_not_block_next_phone_job(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "vmos_publishing_enabled", True)
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "expiring_live_account",
        "password": "test-password", "vmosPadCode": "PAD-LIVE", "publishVia": "vmos",
    })
    account_id = created.json()["id"]
    base = f"/accounts/{account_id}/vmos/live"
    first = await auth_client.post(f"{base}/control")
    assert first.status_code == 200, first.text
    first_id = first.json()["leaseId"]
    async with SessionMaker() as session:
        task = await session.get(VmosTask, first_id)
        task.result_json = {"expires_at": (datetime.now(UTC) - timedelta(seconds=1)).isoformat()}
        await session.commit()

    second = await auth_client.post(f"{base}/control")
    assert second.status_code == 200, second.text
    assert second.json()["leaseId"] != first_id
    async with SessionMaker() as session:
        old = await session.get(VmosTask, first_id)
        assert old.status == "cancelled"
    assert (await auth_client.post(f"{base}/control/{first_id}/heartbeat")).status_code == 409


@pytest.mark.asyncio
async def test_other_user_cannot_open_phone_stream(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "vmos_publishing_enabled", True)
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "private_live_account",
        "password": "test-password", "vmosPadCode": "PAD-LIVE", "publishVia": "vmos",
    })
    account_id = created.json()["id"]
    from httpx import ASGITransport, AsyncClient
    from app.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test/api") as outsider:
        registered = await outsider.post("/auth/register", json={
            "name": "Другой пользователь", "email": "other@example.com", "password": "secret123",
        })
        assert registered.status_code == 201
        response = await outsider.post(f"/accounts/{account_id}/vmos/live/session")
        assert response.status_code == 404
        assert (await outsider.get(f"/accounts/{account_id}/vmos/preview")).status_code == 404
