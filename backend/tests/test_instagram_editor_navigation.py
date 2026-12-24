from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_instagram import InstagramAccountMissing, InstagramPhone
from app.services.vmos_screen import PhoneScreen, ScreenLine


def view(*rows):
    return PhoneScreen(tuple(ScreenLine(text, 100, y-20, 800, y+20) for text, y in rows))


def setup_phone(monkeypatch, screens, user=12):
    client = SimpleNamespace(phone_command=AsyncMock(return_value=
        f'mCurrentFocus=Window{{x u{user} com.instagram.android/.activity.MainTabActivity}}'))
    phone = InstagramPhone(client, 'PAD', 'account', android_user_id=12)
    monkeypatch.setattr(phone, '_open_app', AsyncMock())
    monkeypatch.setattr(phone, '_screen', AsyncMock(side_effect=screens))
    monkeypatch.setattr(phone, '_back', AsyncMock())
    monkeypatch.setattr(phone, '_tap', AsyncMock())
    return phone


@pytest.mark.parametrize('title', ['Редактировать профиль', 'Edit profile', 'Modifier le profil'])
async def test_profile_verification_leaves_editor_before_any_footer_tap(monkeypatch, title):
    editor = view((title, 140), ('account', 950), ('Автор ИИ', 2150))
    owner = PhoneScreen((ScreenLine('account', 310, 120, 700, 160),
                         ScreenLine('Edit profile', 100, 830, 500, 870)))
    phone = setup_phone(monkeypatch, [editor, owner])
    await phone.verify_account()
    phone._back.assert_awaited_once()
    phone._tap.assert_not_awaited()


async def test_failed_editor_back_never_taps_settings_at_footer_position(monkeypatch):
    editor = view(('Edit profile', 140), ('account', 950), ('Автор ИИ', 2150))
    phone = setup_phone(monkeypatch, [editor, editor])
    with pytest.raises(VMOSCloudError, match='не закрыл редактор'):
        await phone.verify_account()
    phone._back.assert_awaited_once()
    phone._tap.assert_not_awaited()


async def test_editor_of_another_copy_is_never_navigated(monkeypatch):
    phone = setup_phone(monkeypatch, [view(('Edit profile', 140))], user=10)
    with pytest.raises(InstagramAccountMissing, match='назначенной копии'):
        await phone.verify_account()
    phone._back.assert_not_awaited()
    phone._tap.assert_not_awaited()


async def test_editor_back_timeout_has_no_secondary_navigation(monkeypatch):
    phone = setup_phone(monkeypatch, [view(('Edit profile', 140))])
    phone._back.side_effect = VMOSCloudError('timeout')
    with pytest.raises(VMOSCloudError, match='timeout'):
        await phone.verify_account()
    phone._tap.assert_not_awaited()
