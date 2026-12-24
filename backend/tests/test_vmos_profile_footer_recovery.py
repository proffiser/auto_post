from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_tiktok import TikTokPhone
from app.services.vmos_profile_phone import TikTokAccountMismatch
from app.services.vmos_screen import PhoneScreen, ScreenLine


@pytest.mark.parametrize('height,owner', [(2340, 'expected'), (2400, 'expected'), (2340, 'another')])
async def test_missed_inbox_uses_native_scaled_profile_tab_and_exact_owner(monkeypatch, height, owner):
    commands = []
    async def command(_pad, text):
        commands.append(text)
        return f'Physical size: 1080x{height}' if text == 'wm size' else ''
    phone = TikTokPhone(SimpleNamespace(phone_command=command), 'PAD', 'expected', android_user_id=12)
    view = PhoneScreen((ScreenLine('Главная', 35, 2340, 195, 2390),
                        ScreenLine('Профиль', 895, 2340, 1055, 2390)), b'frame')
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', AsyncMock(return_value=view))
    def regional(_self, box, *, languages):
        assert box == (650, 2340, 865, 2390) and languages == 'rus+eng+fra'
        return 'Входящие\n'
    monkeypatch.setattr(PhoneScreen, 'region_text', regional)
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_owner', AsyncMock(return_value=owner))
    phone._tap = AsyncMock()
    if owner != 'expected':
        with pytest.raises(TikTokAccountMismatch):
            await phone._verify_visible_profile(allow_switch=False)
    else:
        assert await phone._verify_visible_profile(allow_switch=False) is False
    assert commands == ['wm size', f'input tap 975 {round(2365 * height / 2400)}']
    phone._tap.assert_not_awaited()


@pytest.mark.parametrize('crop', ['unrecognized', 'image_error'])
async def test_unrecognized_footer_cannot_authorize_native_navigation(monkeypatch, crop):
    command = AsyncMock()
    phone = TikTokPhone(SimpleNamespace(phone_command=command), 'PAD', 'expected', android_user_id=12)
    view = PhoneScreen((ScreenLine('Главная', 35, 2340, 195, 2390),
                        ScreenLine('Профиль', 895, 2340, 1055, 2390)), b'frame')
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', AsyncMock(return_value=view))
    def regional(*_args, **_kwargs):
        if crop == 'image_error':
            raise VMOSCloudError('OCR unavailable')
        return 'Something else'
    monkeypatch.setattr(PhoneScreen, 'region_text', regional)
    phone._native_camera_nodes = AsyncMock(return_value=None)
    class ExistingFallback(Exception):
        pass
    phone._tap = AsyncMock(side_effect=ExistingFallback)
    with pytest.raises(ExistingFallback):
        await phone._verify_visible_profile(allow_switch=False)
    command.assert_not_awaited()
