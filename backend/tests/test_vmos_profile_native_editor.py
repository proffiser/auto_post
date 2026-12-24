from unittest.mock import AsyncMock

import pytest

from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_profile_phone import ProfilePhone, TikTokAccountMismatch
from test_native_identity_capacity import editor_nodes


def phone():
    client = type("Client", (), {"phone_command": AsyncMock(), "screenshot": AsyncMock()})()
    return ProfilePhone(client, "PAD")


@pytest.mark.asyncio
async def test_existing_native_editor_avoids_truncated_tree_and_ocr(monkeypatch):
    editor = phone();editor._visual = True
    monkeypatch.setattr(editor, "_native_nodes", AsyncMock(return_value=editor_nodes("expected")))
    legacy = AsyncMock(side_effect=AssertionError("Do not use a truncated tree"))
    monkeypatch.setattr(editor, "visible_nodes", legacy)
    await editor.open_editor("@expected")
    assert editor._visual is False
    legacy.assert_not_awaited()


@pytest.mark.asyncio
async def test_native_editor_wrong_owner_stops_before_navigation(monkeypatch):
    editor = phone()
    monkeypatch.setattr(editor, "_native_nodes", AsyncMock(return_value=editor_nodes("another")))
    legacy = AsyncMock();monkeypatch.setattr(editor, "visible_nodes", legacy)
    with pytest.raises(TikTokAccountMismatch):await editor.open_editor("expected")
    legacy.assert_not_awaited()


@pytest.mark.asyncio
async def test_visual_profile_navigation_switches_to_native_field_editing(monkeypatch):
    editor = phone()
    monkeypatch.setattr(editor, "_native_nodes", AsyncMock(side_effect=[[], editor_nodes("expected")]))
    monkeypatch.setattr(editor, "visible_nodes", AsyncMock(return_value=[]))
    navigate = AsyncMock();monkeypatch.setattr(editor, "_open_editor_visual", navigate)
    await editor.open_editor("expected")
    navigate.assert_awaited_once_with("expected")
    assert editor._visual is False


@pytest.mark.asyncio
async def test_unavailable_native_tree_preserves_existing_visual_fallback(monkeypatch):
    editor = phone()
    monkeypatch.setattr(editor, "_native_nodes", AsyncMock(side_effect=VMOSCloudError("Unavailable")))
    monkeypatch.setattr(editor, "visible_nodes", AsyncMock(return_value=[]))
    navigate = AsyncMock();monkeypatch.setattr(editor, "_open_editor_visual", navigate)
    await editor.open_editor("expected")
    navigate.assert_awaited_once_with("expected")
    assert editor._visual is True
