from datetime import datetime, UTC
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.vmos_phone_tiktok import TikTokPhone
from app.services.vmos_screen import PhoneScreen, ScreenLine


@pytest.mark.parametrize('mode', ['bound_detail', 'wrong_user', 'wrong_package', 'editor'])
async def test_review_returns_from_only_bound_published_detail_before_owner_check(monkeypatch, mode):
    user = 14 if mode == 'wrong_user' else 15
    package = 'other.app' if mode == 'wrong_package' else 'com.ss.android.ugc.trill'
    activity = 'VideoPublishActivity' if mode == 'editor' else 'detail.ui.DetailActivity'
    focus = f'topResumedActivity=ActivityRecord{{x u{user} {package}/com.ss.android.ugc.aweme.{activity}}}'
    client = SimpleNamespace(screenshot=object(), phone_command=AsyncMock(return_value=focus))
    phone = TikTokPhone(client, 'PAD', 'expected', android_user_id=15,
                        package_name='com.ss.android.ugc.trill')
    detail = PhoneScreen((ScreenLine('Просмотры: 0', 30, 2300, 300, 2350),), b'frame')
    profile = PhoneScreen((ScreenLine('@expected', 200, 550, 700, 600),
                           ScreenLine('Поделиться профилем', 300, 800, 700, 850)))
    reader = AsyncMock(side_effect=[detail, profile])
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', reader)
    monkeypatch.setattr(PhoneScreen, 'selected_profile_tab', lambda *_: (0, 1100))
    phone.profile.back = AsyncMock()
    phone.verify_account = AsyncMock()

    class PublicGridReached(Exception):
        pass

    phone._native_public_grid_tile = AsyncMock(side_effect=PublicGridReached)
    if mode == 'bound_detail':
        with pytest.raises(PublicGridReached):
            await phone._share_url(datetime.now(UTC))
        phone.profile.back.assert_awaited_once()
        assert reader.await_count == 2
    else:
        assert await phone._share_url(datetime.now(UTC)) is None
        phone.profile.back.assert_not_awaited()
        assert reader.await_count == 1
    phone.verify_account.assert_not_awaited()
