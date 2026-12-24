from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.vmos_phone_tiktok import TikTokPhone
from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_screen import PhoneScreen, ScreenLine


@pytest.mark.parametrize("editor,native_owner,opens", [
    (True, None, True),
    (False, None, False),
    (True, "foreign_owner", False),
    (False, "fixture_x_y", True),
])
async def test_exact_fresh_editor_can_resolve_missing_header_but_never_wrong_owner(
    monkeypatch, editor, native_owner, opens,
):
    client=SimpleNamespace(screenshot=object(),phone_command=AsyncMock())
    phone=TikTokPhone(client,"PAD","fixture_x_y",android_user_id=14)
    phone.verify_account=AsyncMock(return_value=editor)
    phone.profile.back=AsyncMock()
    phone._foreground=AsyncMock()
    phone._native_public_grid_tile=AsyncMock(return_value=None)
    screen=PhoneScreen((ScreenLine("@fixture x_y",20,320,440,390),))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",AsyncMock(return_value=screen))
    monkeypatch.setattr(PhoneScreen,"selected_profile_tab",lambda self,y:(0,850))
    monkeypatch.setattr(PhoneScreen,"public_grid_tile_y",lambda self,y:1100)
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_owner",
                        AsyncMock(return_value=native_owner))
    class TileOpened(Exception):
        pass
    phone._tap=AsyncMock(side_effect=TileOpened())
    if opens:
        with pytest.raises(TileOpened):
            await phone._share_url(datetime.now(UTC))
        phone._tap.assert_awaited_once_with(150,1100)
        assert phone.phone_review_proof["owner_handle_verified"] is True
        if editor:phone._foreground.assert_awaited_once()
    else:
        assert await phone._share_url(datetime.now(UTC)) is None
        phone._tap.assert_not_awaited()


async def test_unisolated_profile_cannot_use_an_old_or_missing_native_owner(monkeypatch):
    client=SimpleNamespace(screenshot=object(),phone_command=AsyncMock())
    phone=TikTokPhone(client,"PAD","fixture_x_y")
    phone.verify_account=AsyncMock(return_value=True)
    phone.profile.back=AsyncMock()
    phone._tap=AsyncMock()
    screen=PhoneScreen((ScreenLine("@fixture x_y",20,320,440,390),))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",AsyncMock(return_value=screen))
    monkeypatch.setattr(PhoneScreen,"selected_profile_tab",lambda self,y:(0,850))
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_owner",AsyncMock(return_value=None))
    assert await phone._share_url(datetime.now(UTC)) is None
    phone._tap.assert_not_awaited()


async def test_editor_navigation_must_remain_in_assigned_copy(monkeypatch):
    client=SimpleNamespace(screenshot=object(),phone_command=AsyncMock())
    phone=TikTokPhone(client,"PAD","fixture_x_y",android_user_id=14)
    phone.verify_account=AsyncMock(return_value=True)
    phone.profile.back=AsyncMock()
    phone._foreground=AsyncMock(side_effect=VMOSCloudError("wrong copy"))
    phone._tap=AsyncMock()
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(return_value=PhoneScreen(())))
    with pytest.raises(VMOSCloudError,match="wrong copy"):
        await phone._share_url(datetime.now(UTC))
    phone._tap.assert_not_awaited()
