"""A rebooted secondary Instagram copy must start without crossing accounts."""
from unittest.mock import AsyncMock

import pytest

from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_instagram import InstagramPhone


class StoppedCopy:
    def __init__(self):
        self.started = False
        self.focus = 0
        self.commands = []

    async def phone_command(self, pad, command):
        assert pad == 'PAD'
        self.commands.append(command)
        if command.startswith('pm list packages'):
            return 'package:com.instagram.android'
        if command.startswith('dumpsys window'):
            return f'mCurrentFocus=Window{{x u{self.focus} com.instagram.android/.Main}}'
        if command.startswith('cmd package resolve-activity'):
            return 'com.instagram.android/.Main' if self.started else 'No activity found'
        if command.startswith('am start -W --user 17 '):
            assert self.started
            self.focus = 17
            return 'Status: ok'
        raise AssertionError(command)


async def test_stopped_bound_copy_is_activated_before_launcher_resolution(monkeypatch):
    client = StoppedCopy()
    async def activate(vmos, pad, user):
        assert vmos is client and pad == 'PAD' and user == 17
        client.started = True
    monkeypatch.setattr('app.services.vmos_phone_instagram.activate_profile_user', activate)
    await InstagramPhone(client, 'PAD', 'expected_owner', android_user_id=17)._open_app()
    assert client.focus == 17
    assert all('--user 0' not in command for command in client.commands)


async def test_activation_failure_cannot_resolve_or_launch_another_copy(monkeypatch):
    client = StoppedCopy()
    monkeypatch.setattr('app.services.vmos_phone_instagram.activate_profile_user',
                        AsyncMock(side_effect=VMOSCloudError('Switch refused')))
    with pytest.raises(VMOSCloudError, match='Switch refused'):
        await InstagramPhone(client, 'PAD', 'expected_owner', android_user_id=17)._open_app()
    assert not any(command.startswith(('cmd package resolve-activity', 'am start')) for command in client.commands)
