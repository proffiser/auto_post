"""Production switch must prevent browser/API publishing without rewriting accounts."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import Account, Post, PostStatus
from app.services import posting, vmos_tiktok
from tests.test_posts import make_account, make_ready_project


async def test_vmos_only_rejects_browser_account_and_keeps_existing_editable(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "vmos_only_publishing", False)
    monkeypatch.setattr(settings, "vmos_allowed_pad_codes", "")
    account_id = await make_account(auth_client, "legacy_browser")
    monkeypatch.setattr(settings, "vmos_only_publishing", True)
    monkeypatch.setattr(settings, "vmos_publishing_enabled", True)

    rejected = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "new_browser", "password": "secret",
        "publishVia": "browser",
    })
    assert rejected.status_code == 422
    assert rejected.json()["code"] == "VMOS_DEVICE_REQUIRED"

    edited = await auth_client.patch(f"/accounts/{account_id}", json={
        "groupTag": "Сохранённая группа", "publishVia": "browser",
    })
    assert edited.status_code == 200
    assert edited.json()["publishVia"] == "browser"

    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "new_vmos", "password": "secret",
        "publishVia": "vmos", "vmosPadCode": "PAD-NEW",
    })
    assert created.status_code == 201
    assert created.json()["publishVia"] == "vmos"

    old_form = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "old_form_vmos", "password": "secret",
        "publishVia": "browser", "vmosPadCode": "PAD-OLD-FORM",
    })
    assert old_form.status_code == 201
    assert old_form.json()["publishVia"] == "vmos"

    instagram = await auth_client.post("/accounts", json={
        "platform": "instagram", "username": "not_tiktok", "password": "secret",
        "publishVia": "browser", "vmosPadCode": "PAD-OLD-FORM",
    })
    assert instagram.status_code == 201
    assert instagram.json()["publishVia"] == "vmos"

    instagram_without_phone = await auth_client.post("/accounts", json={
        "platform": "instagram", "username": "instagram_no_phone", "password": "secret",
        "publishVia": "browser",
    })
    assert instagram_without_phone.status_code == 422
    assert instagram_without_phone.json()["code"] == "VMOS_DEVICE_REQUIRED"

    downgrade = await auth_client.patch(f"/accounts/{created.json()['id']}", json={"publishVia": "browser"})
    assert downgrade.status_code == 422
    assert downgrade.json()["code"] == "VMOS_ONLY_PUBLISHING"


async def test_vmos_only_rejects_scheduling_and_worker_dispatch_for_legacy_account(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "vmos_only_publishing", False)
    monkeypatch.setattr(settings, "vmos_allowed_pad_codes", "")
    project_id = await make_ready_project(auth_client)
    account_id = await make_account(auth_client, "legacy_publish")
    scheduled_time = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
    old = await auth_client.post("/posts/schedule", json={
        "projectId": project_id, "accountId": account_id,
        "scheduledTime": scheduled_time,
    })
    assert old.status_code == 201

    monkeypatch.setattr(settings, "vmos_only_publishing", True)
    blocked = await auth_client.post("/posts/schedule", json={
        "projectId": project_id, "accountId": account_id,
        "scheduledTime": scheduled_time,
    })
    assert blocked.status_code == 422
    assert blocked.json()["code"] == "VMOS_ONLY_PUBLISHING"

    async def no_browser(*_args):
        pytest.fail("browser publisher was called")

    monkeypatch.setattr(posting, "publish", no_browser)
    with pytest.raises(Exception):
        await posting.publish_post(int(old.json()["id"]))
    async with SessionMaker() as session:
        post = await session.get(Post, int(old.json()["id"]))
        account = await session.get(Account, UUID(account_id))
        assert post.status is PostStatus.failed
        assert post.attempts == 0
        assert account.publish_via.value == "browser"


async def test_vmos_only_allows_instagram_phone_scheduling(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "vmos_only_publishing", True)
    monkeypatch.setattr(settings, "vmos_publishing_enabled", True)
    monkeypatch.setattr(settings, "vmos_allowed_pad_codes", "")
    project_id = await make_ready_project(auth_client)
    created = await auth_client.post("/accounts", json={
        "platform": "instagram", "username": "ig_vmos_schedule",
        "password": "secret", "publishVia": "vmos",
        "vmosPadCode": "PAD-IG-SCHEDULE",
    })
    assert created.status_code == 201, created.text

    scheduled = await auth_client.post("/posts/schedule", json={
        "projectId": project_id, "accountId": created.json()["id"],
        "scheduledTime": (datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
    })
    assert scheduled.status_code == 201, scheduled.text
    assert scheduled.json()["platform"] == "instagram"
    assert scheduled.json()["status"] == "scheduled"


async def test_phone_allowlist_shows_only_samsung_and_rejects_other_pad(auth_client, monkeypatch):
    class Devices:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def list_devices(self):
            return [
                {"padCode": "PAD-SAMSUNG", "padName": "Samsung Galaxy S21+ 5G"},
                {"padCode": "PAD-PIXEL", "padName": "Google Pixel 11 Pro"},
            ]

    monkeypatch.setattr(settings, "vmos_only_publishing", True)
    monkeypatch.setattr(settings, "vmos_publishing_enabled", True)
    monkeypatch.setattr(settings, "vmos_allowed_pad_codes", "PAD-SAMSUNG")
    monkeypatch.setattr(vmos_tiktok, "client", Devices)

    phones = await auth_client.get("/accounts/vmos-devices")
    assert phones.status_code == 200
    assert [phone["padCode"] for phone in phones.json()] == ["PAD-SAMSUNG"]

    blocked = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "pixel_account", "password": "secret",
        "publishVia": "vmos", "vmosPadCode": "PAD-PIXEL",
    })
    assert blocked.status_code == 422
    assert blocked.json()["code"] == "VMOS_DEVICE_NOT_AVAILABLE"

    allowed = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "samsung_account", "password": "secret",
        "publishVia": "vmos", "vmosPadCode": "PAD-SAMSUNG",
    })
    assert allowed.status_code == 201
    switched = await auth_client.patch(f"/accounts/{allowed.json()['id']}", json={
        "vmosPadCode": "PAD-PIXEL",
    })
    assert switched.status_code == 422
    assert switched.json()["code"] == "VMOS_DEVICE_NOT_AVAILABLE"
