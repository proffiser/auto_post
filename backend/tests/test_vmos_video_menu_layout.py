from types import SimpleNamespace
from unittest.mock import AsyncMock
from datetime import datetime, UTC

import pytest

from app.services.vmos_phone_tiktok import TikTokPhone
from app.services.vmos_screen import PhoneScreen, ScreenLine


@pytest.mark.parametrize('positions,expected', [([2041, 1944, 1944], 1944),
                                                ([2041, None, 1944, 1944], 1944),
                                                ([2041, 1944, 2041, 1944, 2041], None)])
async def test_owner_video_menu_waits_for_caption_balloon_layout(monkeypatch, positions, expected):
    views = [SimpleNamespace(video_menu_y=lambda y=y: y) for y in positions]
    reader = AsyncMock(side_effect=views[1:])
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', reader)
    monkeypatch.setattr('app.services.vmos_phone_tiktok.asyncio.sleep', AsyncMock())
    phone = TikTokPhone(object(), 'PAD', 'expected', android_user_id=15)
    phone._tap = AsyncMock()
    assert await phone._settled_video_menu(views[0]) == expected
    assert reader.await_count == len(views) - 1
    phone._tap.assert_not_awaited()


@pytest.mark.parametrize('settled', [1944, None])
async def test_owner_public_grid_uses_settled_menu_or_stops(monkeypatch, settled):
    profile = PhoneScreen((ScreenLine('@expected', 200, 550, 700, 600),
                           ScreenLine('Поделиться профилем', 300, 800, 700, 850)))
    video = PhoneScreen((ScreenLine('Просмотры: 0', 30, 2300, 300, 2350),), b'frame')
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', AsyncMock(side_effect=[profile, video]))
    monkeypatch.setattr(PhoneScreen, 'selected_profile_tab', lambda *_: (0, 1100))
    monkeypatch.setattr(PhoneScreen, 'video_menu_y', lambda *_: 2041)
    phone = TikTokPhone(SimpleNamespace(screenshot=object()), 'PAD', 'expected', android_user_id=15)
    phone._native_public_grid_tile = AsyncMock(return_value={'bounds': '[0,1100][358,1600]'})
    phone.profile._native_tap = AsyncMock()
    phone.profile.back = AsyncMock()
    phone._settled_video_menu = AsyncMock(return_value=settled)

    class MenuOpened(Exception):
        pass

    phone._tap = AsyncMock(side_effect=MenuOpened)
    if settled is not None:
        with pytest.raises(MenuOpened):
            await phone._share_url(datetime.now(UTC))
        phone._tap.assert_awaited_once_with(990, settled)
    else:
        assert await phone._share_url(datetime.now(UTC)) is None
        phone._tap.assert_not_awaited()
        phone.profile.back.assert_awaited_once()
    phone._settled_video_menu.assert_awaited_once_with(video)
