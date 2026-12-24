from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.vmos_phone_instagram import InstagramPhone


@pytest.mark.parametrize('focus,resumed,expected', [
    ('mCurrentFocus=Window{x u10 .}', 'topResumedActivity=ActivityRecord{x u10 com.instagram.android/com.instagram.modal.ModalActivity t14}', True),
    ('mCurrentFocus=Window{x u10 .}\n\nFailed to write while dumping service window: Broken pipe', 'topResumedActivity=ActivityRecord{x u10 com.instagram.android/.activity.MainTabActivity t14}', True),
    ('mCurrentFocus=Window{x u11 .}', 'topResumedActivity=ActivityRecord{x u10 com.instagram.android/.activity.MainTabActivity t14}', False),
    ('mCurrentFocus=Window{x u10 .}', 'topResumedActivity=ActivityRecord{x u11 com.instagram.android/.activity.MainTabActivity t14}', False),
    ('mCurrentFocus=Window{x u10 .}', 'topResumedActivity=ActivityRecord{x u10 other.app/.Main t14}', False),
    ('mCurrentFocus=Window{x u10 other.app/.Main}', 'topResumedActivity=ActivityRecord{x u10 com.instagram.android/.activity.MainTabActivity t14}', False),
    ('mCurrentFocus=Window{x u10 com.android.permissioncontroller/.GrantPermissionsActivity}', 'topResumedActivity=ActivityRecord{x u10 com.instagram.android/.activity.MainTabActivity t14}', False),
    ('mCurrentFocus=null', 'topResumedActivity=ActivityRecord{x u10 com.instagram.android/.activity.MainTabActivity t14}', False),
    ('mCurrentFocus=Window{x u10 .}', 'ActivityRecord{x u10 com.instagram.android/.activity.MainTabActivity t14}', False),
])
async def test_anonymous_popup_requires_exact_bound_resumed_app(focus, resumed, expected):
    command = AsyncMock(return_value=resumed)
    phone = InstagramPhone(SimpleNamespace(phone_command=command), 'PAD', 'account', android_user_id=10)
    assert await phone._app_focused(focus, {'com.instagram.android'}) is expected
    if 'other.app/.Main}' in focus or 'permissioncontroller/' in focus or 'u11 .' in focus or 'null' in focus:
        command.assert_not_awaited()


async def test_existing_anonymous_popup_does_not_relaunch_or_consume_open_attempts():
    async def command(pad, value):
        assert pad == 'PAD'
        if value == 'pm list packages --user 10 com.instagram.android':
            return 'package:com.instagram.android\n'
        if value == 'dumpsys window | grep -m 1 mCurrentFocus':
            return 'mCurrentFocus=Window{x u10 .}\n'
        if value == 'dumpsys activity activities | grep topResumedActivity | tail -1':
            return 'topResumedActivity=ActivityRecord{x u10 com.instagram.android/com.instagram.modal.ModalActivity t14}\n'
        raise AssertionError('An already foreground app must not be relaunched')
    client = SimpleNamespace(phone_command=AsyncMock(side_effect=command))
    phone = InstagramPhone(client, 'PAD', 'account', android_user_id=10)
    await phone._open_app()
    assert client.phone_command.await_count == 3
