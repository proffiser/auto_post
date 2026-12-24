from unittest.mock import AsyncMock

import pytest

from app.services import vmos_android_profiles as profiles
from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_instagram import InstagramPhone
from app.services.vmos_screen import PhoneScreen, ScreenLine
from tests.test_vmos_android_profiles import PermissionPhone


def request(text='Разрешить приложению Instagram отправлять уведомления?'):
    return PhoneScreen((ScreenLine(text, 150, 800, 950, 1100),
                        ScreenLine('ЗАПРЕТИТЬ', 200, 1450, 900, 1550)))


@pytest.mark.parametrize('message', [
    'Разрешить приложению Instagram отправлять уведомления?',
    'Allow Instagram to send notifications?',
])
async def test_notification_is_declined_in_exact_instagram_copy(monkeypatch, message):
    client = PermissionPhone()
    async def read(*args):
        return request(message) if client.overlay else PhoneScreen(())
    monkeypatch.setattr(profiles, 'read_screen', read)
    assert await profiles.dismiss_notification_permission(client, 'PAD', request(message),
                                                          android_user_id=10, app_name='Instagram')
    assert client.taps == [(550, 1500)]


async def test_notification_never_taps_another_android_copy():
    client = PermissionPhone()
    with pytest.raises(VMOSCloudError, match='назначенной копии Instagram'):
        await profiles.dismiss_notification_permission(client, 'PAD', request(),
                                                      android_user_id=12, app_name='Instagram')
    assert not client.taps


@pytest.mark.parametrize('message', [
    'Разрешить приложению TikTok отправлять уведомления?',
    'Разрешить приложению Instagram доступ к контактам?',
    'Разрешить приложению Instagram снимать фото и видео?',
    'Проверьте уведомления Instagram на другом устройстве',
])
async def test_other_permissions_and_login_approvals_are_not_dismissed(message):
    client = PermissionPhone()
    assert not await profiles.dismiss_notification_permission(client, 'PAD', request(message),
                                                             android_user_id=10, app_name='Instagram')
    assert not client.taps


async def test_instagram_screen_recovers_owner_view_after_optional_prompt(monkeypatch):
    client = PermissionPhone()
    owner = PhoneScreen((ScreenLine('account', 310, 110, 700, 160),
                         ScreenLine('Редактировать профиль', 100, 800, 500, 900)))
    async def read(*args):
        return request() if client.overlay else owner
    monkeypatch.setattr(profiles, 'read_screen', read)
    monkeypatch.setattr('app.services.vmos_phone_instagram.read_screen', read)
    phone = InstagramPhone(client, 'PAD', 'account', android_user_id=10)
    current = await phone._screen()
    assert current is owner and phone._owner_profile(current)
    assert client.taps == [(550, 1500)]


async def test_instagram_open_handles_notification_controller_after_launch(monkeypatch):
    class Client(PermissionPhone):
        async def phone_command(self, pad, command):
            if command.startswith('pm list packages'):
                return 'package:com.instagram.android\n'
            if command.startswith('cmd package resolve-activity'):
                return 'com.instagram.android/.activity.MainTabActivity\n'
            if command.startswith('am start'):
                return 'Status: ok\n'
            if command.startswith('dumpsys window'):
                package = ('com.android.permissioncontroller/.permission.ui.GrantPermissionsActivity'
                           if self.overlay else 'com.instagram.android/.activity.MainTabActivity')
                return f'mCurrentFocus=Window{{x u10 {package}}}\n'
            return await super().phone_command(pad, command)
    client = Client()
    async def read(*args):
        return request() if client.overlay else PhoneScreen(())
    monkeypatch.setattr(profiles, 'read_screen', read)
    monkeypatch.setattr('app.services.vmos_phone_instagram.activate_profile_user', AsyncMock())
    await InstagramPhone(client, 'PAD', 'account', android_user_id=10)._open_app()
    assert client.taps == [(550, 1500)]
