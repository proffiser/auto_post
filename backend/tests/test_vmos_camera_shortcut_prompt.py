from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_tiktok import TikTokPhone
from app.services.vmos_screen import PhoneScreen, ScreenLine


def prompt():
    return PhoneScreen((ScreenLine('Add to Home screen', 130, 870, 800, 940),
                        ScreenLine('TikTok-camera', 350, 1070, 700, 1130),
                        ScreenLine('ANNULEREN', 290, 1530, 520, 1610)))


@pytest.mark.parametrize('mode', ['known', 'wrong_user', 'wrong_app', 'other_shortcut', 'ambiguous', 'unchanged'])
async def test_camera_shortcut_denial_requires_exact_system_activity_and_visible_type(monkeypatch, mode):
    user = 14 if mode == 'wrong_user' else 15
    package = 'other.app' if mode == 'wrong_app' else 'com.android.mxLauncher3'
    focus = f'topResumedActivity=ActivityRecord{{x u{user} {package}/com.android.launcher3.dragndrop.AddItemActivity}}'
    phone = TikTokPhone(SimpleNamespace(phone_command=AsyncMock(return_value=focus)), 'PAD', 'wanted', android_user_id=15)
    current = prompt()
    if mode == 'other_shortcut': current = PhoneScreen((current.lines[0], ScreenLine('Other-camera', 350, 1070, 700, 1130), current.lines[-1]))
    if mode == 'ambiguous': current = PhoneScreen((*current.lines, current.lines[-1]))
    if mode == 'unchanged': phone.phone_review_proof['camera_shortcut_declined'] = True
    phone._tap = AsyncMock()
    if mode in {'wrong_user', 'wrong_app', 'ambiguous', 'unchanged'}:
        with pytest.raises(VMOSCloudError): await phone._dismiss_camera_shortcut_prompt(current)
    else:
        assert await phone._dismiss_camera_shortcut_prompt(current) is (mode == 'known')
    assert phone._tap.await_count == (1 if mode == 'known' else 0)


async def test_shortcut_prompt_during_submission_never_taps_publish_again(monkeypatch):
    from app.services.vmos_phone_tiktok import _visible_submission_feed
    focus = 'topResumedActivity=ActivityRecord{x u15 com.android.mxLauncher3/com.android.launcher3.dragndrop.AddItemActivity}'
    phone = TikTokPhone(SimpleNamespace(screenshot=object(), phone_command=AsyncMock(return_value=focus)),
                        'PAD', 'wanted', android_user_id=15)
    feed = PhoneScreen((ScreenLine('Рекомендации', 500, 200, 900, 260),
                        ScreenLine('Главная', 30, 2300, 200, 2370),
                        ScreenLine('Профиль', 850, 2300, 1050, 2370)))
    assert _visible_submission_feed(feed)
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', AsyncMock(side_effect=[prompt(), feed]))
    phone.profile.dismiss_optional_data_prompt = AsyncMock(return_value=False)
    phone._tap = AsyncMock()
    await phone._complete_publish_confirmations()
    phone._tap.assert_awaited_once_with(405, 1570)
    assert phone.phone_review_proof['camera_shortcut_declined'] is True
