from unittest.mock import AsyncMock

import pytest

from app.services.vmos_profile_phone import ProfilePhone, TikTokAccountMismatch, Node
from app.services.vmos_screen import PhoneScreen, ScreenLine
from test_native_identity_capacity import editor_nodes


def bio_nodes(handle, value):
    return editor_nodes(handle) + [
        {"text": "Описание", "bounds": "[79,1271][388,1361]"},
        {"text": value, "bounds": "[388,1271][956,1541]"},
    ]


@pytest.mark.asyncio
async def test_saved_bio_is_read_without_typing_or_saving_again(monkeypatch):
    phone = ProfilePhone(object(), "PAD")
    opened = AsyncMock();monkeypatch.setattr(phone, "open_editor", opened)
    monkeypatch.setattr(phone, "_native_nodes", AsyncMock(return_value=bio_nodes("expected", "Точный текст — описание.")))
    assert await phone.bio_is_saved("expected", "Точный текст — описание.") is True
    assert await phone.bio_is_saved("expected", "Другой текст") is False
    assert opened.await_count == 2


@pytest.mark.asyncio
async def test_same_bio_on_another_account_is_not_accepted(monkeypatch):
    phone = ProfilePhone(object(), "PAD")
    monkeypatch.setattr(phone, "open_editor", AsyncMock())
    monkeypatch.setattr(phone, "_native_nodes", AsyncMock(return_value=bio_nodes("another", "Same text")))
    with pytest.raises(TikTokAccountMismatch):
        await phone.bio_is_saved("expected", "Same text")


@pytest.mark.asyncio
async def test_visual_save_accepts_exact_native_bio_when_ocr_cannot_read_it(monkeypatch):
    value = "Точный текст — описание."
    editor = PhoneScreen((ScreenLine("Изменить профиль", 305, 110, 776, 172),
                          ScreenLine("Описание", 79, 1338, 277, 1370)))
    field = PhoneScreen((ScreenLine("Описание", 45, 276, 658, 352),))
    save = ScreenLine("Сохранить", 796, 128, 1032, 170)
    entered = PhoneScreen((save,), words=(save,))
    client = type("Client", (), {"phone_command": AsyncMock(), "phone_input_text": AsyncMock()})()
    phone = ProfilePhone(client, "PAD")
    monkeypatch.setattr("app.services.vmos_profile_phone.asyncio.sleep", AsyncMock())
    monkeypatch.setattr(PhoneScreen, "red_pixels", lambda *_args: 20)
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=[editor, field, entered, editor]))
    monkeypatch.setattr(phone, "_native_nodes", AsyncMock(return_value=bio_nodes("expected", value)))
    monkeypatch.setattr(phone, "nodes", AsyncMock(side_effect=lambda needle: [
        Node(value, "", "android.widget.EditText", True, True, (90,719,911,854))
    ] if needle == "android.widget.EditText" else []))
    tap = AsyncMock();monkeypatch.setattr(phone, "_screen_tap", tap)
    await phone._change_visual("Описание", value)
    assert [call.args for call in tap.await_args_list] == [(920, 1354), save.center]
    client.phone_input_text.assert_awaited_once_with("PAD", value)
