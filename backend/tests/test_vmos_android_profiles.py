"""A phone command must never silently open TikTok in the wrong Android user."""

import pytest

from app.services import vmos_android_profiles as profiles
from app.services.vmos_android_profiles import foreground_profile, open_profile
from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_screen import PhoneScreen, ScreenLine


class Phone:
    def __init__(self, *, clone_installed: bool = True, focused_user: int = 0):
        self.clone_installed = clone_installed
        self.focused_user = focused_user
        self.current_user = 0
        self.commands: list[str] = []

    async def phone_command(self, _pad: str, command: str) -> str:
        self.commands.append(command)
        if command == "am get-current-user":
            return str(self.current_user)
        if command == "cmd user list -v":
            return ("0: id=0, name=Owner, type=full.SYSTEM\n"
                    "1: id=10, name=Clone, type=profile.CLONE (parentId=0)\n"
                    "2: id=14, name=Secondary, type=full.SECONDARY\n")
        if command.startswith("am switch-user "):
            self.current_user = int(command.rsplit(" ", 1)[1])
            return ""
        if command == "pm list users":
            return "Users:\n UserInfo{0:Owner:13}\n UserInfo{10:Clone:1010}\n"
        if command.startswith("pm list packages --user "):
            if command.startswith("pm list packages --user 10") and not self.clone_installed:
                return ""
            return "package:com.zhiliaoapp.musically\n"
        if command.startswith("cmd package resolve-activity --user "):
            return ("priority=0\ncom.zhiliaoapp.musically/"
                    "com.ss.android.ugc.aweme.splash.SplashActivity\n")
        if command.startswith("am start -W --user "):
            self.focused_user = int(command.split("--user ", 1)[1].split(" ", 1)[0])
            return "Status: ok\n"
        if command.startswith("dumpsys activity activities"):
            return ("topResumedActivity=ActivityRecord{1 u"
                    f"{self.focused_user} com.zhiliaoapp.musically/Activity}}\n")
        raise AssertionError(command)


@pytest.mark.asyncio
async def test_open_clone_targets_user_10_and_confirms_foreground() -> None:
    phone = Phone(focused_user=0)
    await open_profile(phone, "PAD", 10)
    checks = [c for c in phone.commands if c.startswith("pm list packages --user ")]
    assert checks == ["pm list packages --user 10 com.zhiliaoapp.musically"]
    assert phone.focused_user == 10
    assert await foreground_profile(phone, "PAD") == 10
    assert any("am start -W --user 10 -n com.zhiliaoapp.musically/" in command
               for command in phone.commands)


@pytest.mark.asyncio
async def test_missing_clone_cannot_fall_back_to_owner() -> None:
    phone = Phone(clone_installed=False)
    with pytest.raises(VMOSCloudError, match="копия TikTok"):
        await open_profile(phone, "PAD", 10)
    assert not any(command.startswith("am start") for command in phone.commands)


@pytest.mark.asyncio
async def test_secondary_user_is_displayed_before_app_launch():
    phone = Phone()
    await profiles.activate_profile_user(phone, "PAD", 14)
    assert phone.current_user == 14
    assert "am switch-user 14" in phone.commands


@pytest.mark.asyncio
async def test_clone_profile_returns_to_parent_after_secondary_user():
    phone = Phone()
    phone.current_user = 14
    await profiles.activate_profile_user(phone, "PAD", 10)
    assert phone.current_user == 0
    assert "am switch-user 0" in phone.commands
    assert "am switch-user 10" not in phone.commands


@pytest.mark.asyncio
async def test_profile_in_current_parent_does_not_switch_users():
    phone = Phone()
    await profiles.activate_profile_user(phone, "PAD", 10)
    assert not any(command.startswith("am switch-user") for command in phone.commands)


@pytest.mark.asyncio
async def test_unknown_user_cannot_fall_back_to_owner():
    phone = Phone()
    with pytest.raises(VMOSCloudError, match="тип привязанного"):
        await profiles.activate_profile_user(phone, "PAD", 99)
    assert not any(command.startswith("am switch-user") for command in phone.commands)


@pytest.mark.asyncio
async def test_secondary_copy_switches_before_waiting_for_its_activity():
    class SecondaryPhone(Phone):
        async def phone_command(self, pad, command):
            if command == "pm list users":
                return "UserInfo{0:Owner:13}\nUserInfo{14:Fresh:13}\n"
            return await super().phone_command(pad, command)

    phone = SecondaryPhone()
    await open_profile(phone, "PAD", 14)
    start = next(command for command in phone.commands if command.startswith("am start -W"))
    assert phone.current_user == phone.focused_user == 14
    assert phone.commands.index("am switch-user 14") < phone.commands.index(start)


@pytest.mark.asyncio
async def test_secondary_copy_is_started_before_resolving_after_reboot():
    class StoppedUserPhone(Phone):
        async def phone_command(self, pad, command):
            if command.startswith("cmd package resolve-activity") and self.current_user != 14:
                self.commands.append(command)
                return "No activity found\n"
            return await super().phone_command(pad, command)

    phone = StoppedUserPhone()
    await open_profile(phone, "PAD", 14)
    assert phone.focused_user == 14


@pytest.mark.asyncio
async def test_failed_user_switch_cannot_launch_another_copy(monkeypatch):
    class BlockedPhone(Phone):
        async def phone_command(self, pad, command):
            if command.startswith("am switch-user"):
                self.commands.append(command)
                return "Error: switch refused"
            return await super().phone_command(pad, command)

    async def no_sleep(_seconds):
        pass

    monkeypatch.setattr(profiles.asyncio, "sleep", no_sleep)
    phone = BlockedPhone()
    with pytest.raises(VMOSCloudError, match="не переключился"):
        await profiles.activate_profile_user(phone, "PAD", 14)
    assert phone.current_user == 0
    assert not any(command.startswith("am start") for command in phone.commands)


class PermissionPhone(Phone):
    def __init__(self) -> None:
        super().__init__()
        self.overlay = True
        self.taps: list[tuple[int, int]] = []

    async def phone_command(self, pad: str, command: str) -> str:
        if command.startswith("dumpsys activity activities") and self.overlay:
            return ("topResumedActivity=ActivityRecord{1 u10 "
                    "com.google.android.permissioncontroller/Activity}\n")
        return await super().phone_command(pad, command)

    async def screenshot(self, _pad: str) -> bytes:
        return b""

    async def phone_tap(self, _pad: str, x: int, y: int) -> None:
        self.taps.append((x, y))
        self.overlay = False


@pytest.mark.asyncio
async def test_notification_permission_does_not_block_android_profile(monkeypatch) -> None:
    phone = PermissionPhone()

    async def fake_screen(vmos, _pad):
        if vmos.overlay:
            return PhoneScreen((
                ScreenLine("Разрешить приложению", 200, 930, 800, 990),
                ScreenLine("TikTok отправлять", 200, 1000, 800, 1060),
                ScreenLine("уведомления?", 200, 1080, 800, 1140),
                ScreenLine("ЗАПРЕТИТЬ", 220, 1450, 860, 1510),
            ))
        return PhoneScreen(())

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(profiles, "read_screen", fake_screen)
    monkeypatch.setattr(profiles.asyncio, "sleep", no_sleep)
    await open_profile(phone, "PAD", 10)
    assert phone.taps == [(540, 1480)]
    assert phone.focused_user == 10
    assert sum(command.startswith("am start -W --user 10")
               for command in phone.commands) == 2


@pytest.mark.asyncio
async def test_notification_permission_ignores_other_apps(monkeypatch) -> None:
    phone = PermissionPhone()

    async def fake_screen(_vmos, _pad):
        return PhoneScreen((
            ScreenLine("Allow Calculator to send notifications?", 100, 900, 900, 1000),
            ScreenLine("Don't allow", 220, 1450, 860, 1510),
        ))

    monkeypatch.setattr(profiles, "read_screen", fake_screen)
    assert await profiles.dismiss_notification_permission(phone, "PAD") is False
    assert phone.taps == []


@pytest.mark.asyncio
async def test_contacts_permission_is_denied_for_the_bound_tiktok_clone(monkeypatch):
    phone = PermissionPhone()
    request = PhoneScreen((ScreenLine("TikTok доступ к\nконтактам?", 200, 900, 900, 1100),
                           ScreenLine("ЗАПРЕТИТЬ", 200, 1450, 900, 1550)))
    monkeypatch.setattr(profiles, "read_screen", lambda *args: _permission_screen(phone, request))
    assert await profiles.dismiss_notification_permission(phone, "PAD", request,
                                                          android_user_id=10)
    assert phone.taps == [(550, 1500)]


async def _permission_screen(phone, request):
    return request if phone.overlay else PhoneScreen(())


@pytest.mark.asyncio
async def test_location_permission_is_denied_for_the_bound_tiktok_clone(monkeypatch):
    phone = PermissionPhone()
    request = PhoneScreen((ScreenLine("Разрешить TikTok доступ к данным о местоположении устройства?", 100, 800, 1000, 1100),
                           ScreenLine("ЗАПРЕТИТЬ", 200, 1450, 900, 1550)))
    monkeypatch.setattr(profiles, "read_screen", lambda *args: _permission_screen(phone, request))
    assert await profiles.dismiss_notification_permission(phone, "PAD", request, android_user_id=10)
    assert phone.taps == [(550, 1500)]


@pytest.mark.asyncio
async def test_contacts_permission_cannot_deny_a_different_android_user(monkeypatch):
    phone = PermissionPhone()
    request = PhoneScreen((ScreenLine("TikTok доступ к контактам?", 200, 900, 900, 1100),
                           ScreenLine("ЗАПРЕТИТЬ", 200, 1450, 900, 1550)))
    with pytest.raises(VMOSCloudError, match="назначенной копии"):
        await profiles.dismiss_notification_permission(phone, "PAD", request,
                                                      android_user_id=16)
    assert phone.taps == []


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [
    "Toestaan dat TikTok je meldingen stuurt?",
    "Toestaan dat TikTok toegang heeft tot je contacten?",
    "TikTok toegang geven tot je contacten?",
    "Toestaan dat TikTok toegang heeft tot de locatie van dit apparaat?",
])
@pytest.mark.parametrize("android_user_id", [10, 16])
async def test_dutch_optional_permission_keeps_bound_user_check(monkeypatch, message, android_user_id):
    phone = PermissionPhone()
    request = PhoneScreen((ScreenLine(message, 100, 800, 1000, 1100),
                           ScreenLine("NIET TOESTAAN", 200, 1450, 900, 1550)))
    monkeypatch.setattr(profiles, "read_screen", lambda *args: _permission_screen(phone, request))
    if android_user_id == 16:
        with pytest.raises(VMOSCloudError, match="назначенной копии"):
            await profiles.dismiss_notification_permission(phone, "PAD", request, android_user_id=android_user_id)
        assert phone.taps == []
    else:
        assert await profiles.dismiss_notification_permission(phone, "PAD", request, android_user_id=android_user_id)
        assert phone.taps == [(550, 1500)]
