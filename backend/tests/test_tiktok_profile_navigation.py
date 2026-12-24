"""Bottom navigation must work on native 2340px phones and business profiles."""
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock
from PIL import Image
import pytest
from app.services.vmos_phone_tiktok import TikTokPhone
from app.services.vmos_profile_phone import TikTokAccountMismatch
from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_screen import PhoneScreen,ScreenLine

def feed():
    image=io.BytesIO();Image.new('RGB',(1080,2400),'black').save(image,format='PNG')
    return PhoneScreen((ScreenLine('Главная',40,2350,180,2386),ScreenLine('Входящие',690,2350,810,2386),
        ScreenLine('Профиль',920,2350,1026,2386)),image.getvalue())


@pytest.mark.parametrize('height,owner',[(2340,'expected'),(2400,'expected'),(2340,'different')])
async def test_observed_profile_tab_uses_native_size_and_exact_owner(monkeypatch,height,owner):
    command=AsyncMock(side_effect=[f'Physical size: 1080x{height}',''])
    p=TikTokPhone(SimpleNamespace(phone_command=command),'PAD','expected',android_user_id=14)
    p.profile.dismiss_optional_data_prompt=AsyncMock(return_value=False)
    p.profile._pencil_matches=AsyncMock(return_value=False)
    p._native_camera_nodes=AsyncMock(side_effect=AssertionError('Known navigation must not wait for a camera dump'))
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen',AsyncMock(return_value=feed()))
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_owner',AsyncMock(return_value=owner))
    monkeypatch.setattr('app.services.vmos_phone_tiktok.asyncio.sleep',AsyncMock())
    if owner=='expected':assert await p._verify_visible_profile(allow_switch=False) is False
    else:
        with pytest.raises(TikTokAccountMismatch):await p._verify_visible_profile(allow_switch=False)
    assert [c.args[1] for c in command.await_args_list]==['wm size',f'input tap 973 {round(2368*height/2400)}']
    p._native_camera_nodes.assert_not_awaited()


async def test_unrecognized_native_size_does_not_tap(monkeypatch):
    command=AsyncMock(return_value='unknown')
    p=TikTokPhone(SimpleNamespace(phone_command=command),'PAD','expected',android_user_id=14)
    p.profile.dismiss_optional_data_prompt=AsyncMock(return_value=False)
    p.profile._pencil_matches=AsyncMock(return_value=False)
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen',AsyncMock(return_value=feed()))
    with pytest.raises(VMOSCloudError,match='размер'):await p._verify_visible_profile(allow_switch=False)
    command.assert_awaited_once_with('PAD','wm size')
