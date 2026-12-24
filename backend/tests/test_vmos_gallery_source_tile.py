from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_tiktok import TikTokPhone


def tile(left, top, width=353, height=357):
    return {'class': 'android.widget.FrameLayout', 'clickable': 'true', 'enabled': 'true',
            'bounds': f'[{left},{top}][{left+width},{top+height}]'}


@pytest.mark.parametrize('mode', ['normal', 'notice', 'wrong_copy', 'no_first', 'no_tiles'])
async def test_verified_gallery_source_uses_actual_first_tile_not_banner_or_camera(monkeypatch, mode):
    top = 522 if mode == 'notice' else 320
    first = tile(4, top)
    rows = [first, tile(362, top), tile(725, top-5), tile(4, top+365),
            tile(770, 1791, 210, 210)]  # The camera remains behind SAA's picker.
    if mode == 'no_first': rows = [tile(362, top), tile(725, top)]
    if mode == 'no_tiles': rows = [tile(770, 1791, 210, 210)]
    phone = TikTokPhone(SimpleNamespace(phone_command=AsyncMock()), 'PAD', 'wanted', android_user_id=15)
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes', AsyncMock(return_value=rows))
    phone._foreground = AsyncMock(side_effect=VMOSCloudError('wrong copy') if mode == 'wrong_copy' else None)
    phone.profile._native_tap = AsyncMock()
    phone._tap = AsyncMock()
    if mode in {'wrong_copy', 'no_first', 'no_tiles'}:
        with pytest.raises(VMOSCloudError): await phone._select_first_gallery_video()
        phone.profile._native_tap.assert_not_awaited()
    else:
        await phone._select_first_gallery_video()
        phone.profile._native_tap.assert_awaited_once_with(first)
    phone._tap.assert_not_awaited()
