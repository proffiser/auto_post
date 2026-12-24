"""A saved clone package and Android user must survive every phone operation."""
from datetime import UTC, datetime
import pytest
from app.services import vmos_android_profiles as profiles, vmos_tasks, vmos_tiktok
from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_tiktok import TikTokPhone
from app.db.base import SessionMaker
from app.db.models import Account, VmosTask

PACKAGE = "com.nerra.tiktok.clone01"


class Phone:
    def __init__(self, wrong=False):
        self.current = 0
        self.commands = []
        self.wrong = wrong
    async def phone_command(self, pad, command):
        self.commands.append(command)
        if command == "pm list users": return "UserInfo{0:Owner:13}\nUserInfo{14:Copy:13}"
        if command.startswith("pm list packages"): return "package:" + PACKAGE
        if command.startswith("cmd package resolve-activity"):
            return ("com.zhiliaoapp.musically" if self.wrong else PACKAGE) + "/MainActivity"
        if command == "am get-current-user": return str(self.current)
        if command == "cmd user list -v": return "0: id=14, name=Copy, type=full.SECONDARY"
        if command == "am switch-user 14": self.current = 14; return ""
        if command.startswith("am start"): return "Status: ok"
        if command.startswith("dumpsys activity"):
            return "topResumedActivity=ActivityRecord{1 u14 " + PACKAGE + "/MainActivity}"
        if command.startswith("dumpsys window"):
            return "mCurrentFocus=Window{1 u14 " + PACKAGE + "/MainActivity}"
        if command.startswith("uiautomator"):
            return "".join(
                f'<node package="{pkg}" text="{label}" class="android.widget.Button" '
                'bounds="[0,100][400,200]" enabled="true" clickable="true"/>\n'
                for pkg, label in [(PACKAGE, "Profile"), ("com.zhiliaoapp.musically", "Wrong")]
            )
        raise AssertionError(command)


async def test_custom_clone_launcher_focus_and_hierarchy_use_saved_package():
    phone = Phone()
    await profiles.open_profile(phone, "PAD", 14, package_name=PACKAGE)
    assert phone.current == 14
    assert await profiles.foreground_profile(phone, "PAD", PACKAGE) == 14
    assert await profiles.foreground_profile(phone, "PAD") is None
    assert f"am start -W --user 14 -n {PACKAGE}/MainActivity" in phone.commands
    guard = TikTokPhone(phone, "PAD", "expected", android_user_id=14, package_name=PACKAGE)
    await guard._foreground()
    nodes = await guard.profile.visible_nodes()
    assert [n.text for n in nodes] == ["Profile"]
    assert PACKAGE in phone.commands[-1]


async def test_wrong_resolved_package_never_falls_back_to_original():
    phone = Phone(wrong=True)
    guard = TikTokPhone(phone, "PAD", "expected", android_user_id=14, package_name=PACKAGE)
    with pytest.raises(VMOSCloudError):
        await guard.verify_account()
    assert not any(c.startswith(("am start", "monkey")) for c in phone.commands)

async def test_same_package_in_another_android_user_does_not_pass_focus(monkeypatch):
    from unittest.mock import AsyncMock
    phone = Phone()
    original = phone.phone_command
    async def wrong_user(pad, command):
        if command.startswith("dumpsys window"):
            return "mCurrentFocus=Window{1 u0 " + PACKAGE + "/MainActivity}"
        return await original(pad, command)
    phone.phone_command = wrong_user
    monkeypatch.setattr("app.services.vmos_phone_tiktok.asyncio.sleep", AsyncMock())
    guard = TikTokPhone(phone, "PAD", "expected", android_user_id=14, package_name=PACKAGE)
    with pytest.raises(VMOSCloudError):
        await guard._foreground()


@pytest.mark.parametrize("package", ["com.clone;reboot", "com.clone\nx", "com.clone/Activity"])
async def test_invalid_package_is_rejected_before_device_command(package):
    phone = Phone()
    with pytest.raises(ValueError):
        await profiles.open_profile(phone, "PAD", 14, package_name=package)
    assert not phone.commands


async def test_saved_binding_reaches_session_check_and_open_task(auth_client, monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "vmos_publishing_enabled", True)
    response = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "bound_clone", "password": "synthetic",
        "proxy": None, "groupTag": "Test",
        "publishVia": "vmos", "vmosPadCode": "PAD",
    })
    assert response.status_code == 201, response.text
    import uuid
    account_id = uuid.UUID(response.json()["id"])
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        account.vmos_android_user_id = 14
        account.vmos_app_package = PACKAGE
        account.vmos_manual_login_verified_at = datetime.now(UTC)
        await session.commit()
    seen = []
    class Client:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
    class Guard:
        def __init__(self, vmos, pad, handle, **options): seen.append(options)
        async def verify_account(self, **options): return False
    monkeypatch.setattr(vmos_tiktok, "client", Client)
    monkeypatch.setattr(vmos_tasks, "TikTokPhone", Guard)
    checked = await vmos_tasks.check_phone_account(account_id)
    assert checked.status == "success"
    async with SessionMaker() as session:
        task = VmosTask(id=vmos_tasks.direct_task_id(), account_id=account_id,
                        pad_code="PAD", operation="open_profile", status="processing")
        await vmos_tasks.reserve_phone(session, task)
        task_id = task.id
    await vmos_tasks.run_open_profile(task_id)
    async with SessionMaker() as session:
        assert (await session.get(VmosTask, task_id)).status == "success"
    assert seen == [{"android_user_id": 14, "package_name": PACKAGE}] * 2
