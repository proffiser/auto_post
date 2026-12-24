from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_tiktok import TikTokPhone
from app.services.vmos_screen import PhoneScreen, ScreenLine


def frame():
    return PhoneScreen((ScreenLine('Включить уведомления?', 40, 1940, 1040, 2040),
                        ScreenLine('Не сейчас', 180, 2230, 460, 2300)), image=b'frame')


@pytest.mark.parametrize('mode', ['known', 'wrong_copy', 'other_dialog', 'no_decline', 'no_red', 'unchanged'])
async def test_notification_intro_declines_only_observed_bound_optional_prompt(monkeypatch, mode):
    phone = TikTokPhone(SimpleNamespace(), 'PAD', 'wanted', android_user_id=17)
    current = frame()
    if mode == 'other_dialog': current = PhoneScreen((ScreenLine('Подтвердите вход', 40, 1940, 1040, 2040),))
    if mode == 'no_decline': current = PhoneScreen(current.lines[:1], image=b'frame')
    if mode == 'unchanged': phone.phone_review_proof['notification_intro_declined'] = True
    monkeypatch.setattr(PhoneScreen, 'red_pixels', lambda self, box: 0 if mode == 'no_red' else 10000)
    phone._foreground = AsyncMock(side_effect=VMOSCloudError('wrong copy') if mode == 'wrong_copy' else None)
    phone._tap = AsyncMock()
    if mode in {'wrong_copy', 'no_decline', 'no_red', 'unchanged'}:
        with pytest.raises(VMOSCloudError): await phone._dismiss_notification_intro(current)
    else:
        assert await phone._dismiss_notification_intro(current) is (mode == 'known')
    assert phone._tap.await_count == (1 if mode == 'known' else 0)


async def test_profile_verification_closes_notification_before_reading_owner(monkeypatch):
    phone = TikTokPhone(SimpleNamespace(), 'PAD', 'wanted', android_user_id=17)
    owner = PhoneScreen((ScreenLine('@wanted', 100, 340, 600, 400),
                         ScreenLine('Поделиться профилем', 200, 800, 900, 860)))
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', AsyncMock(side_effect=[frame(), owner]))
    monkeypatch.setattr(PhoneScreen, 'red_pixels', lambda self, box: 10000)
    phone._foreground = AsyncMock();phone._tap = AsyncMock()
    phone.profile.dismiss_optional_data_prompt = AsyncMock(return_value=False)
    phone.profile._pencil_matches = AsyncMock(return_value=False)
    assert await phone._verify_visible_profile(allow_switch=False) is False
    phone._tap.assert_awaited_once_with(320, 2265)
