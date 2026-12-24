from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.vmos_phone_tiktok import TikTokPhone, MusicRightsRequired, PhonePublishUncertain
from app.services.vmos_screen import PhoneScreen, ScreenLine


def frame(text):
    return PhoneScreen((ScreenLine(text, 100, 800, 1000, 1600),))


PUBLIC = frame("Опубликовать публичное видео? У вас публичный аккаунт.")
MUSIC = frame("Подтвердить и опубликовать видео? Подтверждение прав на использование музыки.")
FEED = PhoneScreen((ScreenLine("Для вас", 600, 180, 900, 240),
                    ScreenLine("Главная", 30, 2280, 200, 2360),
                    ScreenLine("Профиль", 850, 2280, 1070, 2360)))


def button(text, enabled="true"):
    return {"text": text, "class": "android.widget.Button", "enabled": enabled,
            "bounds": "[540,1498][933,1632]"}


def music_nodes(checked="false", enabled="true"):
    return [{"text": "Подтверждение прав на использование музыки"},
            {"class": "android.widget.CheckBox", "checkable": "true", "checked": checked,
             "enabled": "true", "bounds": "[140,1300][200,1360]"},
            button("Опубликовать видео", enabled)]


def setup(monkeypatch, screens, nodes, *, consent=True):
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock()), "PAD", "account",
                        music_rights_confirmed=consent)
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(side_effect=screens))
    native = AsyncMock(side_effect=nodes)
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_nodes", native)
    monkeypatch.setattr("app.services.vmos_phone_tiktok.asyncio.sleep", AsyncMock())
    tap = AsyncMock()
    monkeypatch.setattr(phone.profile, "_native_tap", tap)
    return phone, tap, native


@pytest.mark.asyncio
async def test_public_then_music_confirmation_completes_in_one_submission(monkeypatch):
    public_nodes = [{"text": "Опубликовать публичное видео? У вас публичный аккаунт."},
                    button("Опубликовать")]
    phone, tap, _ = setup(monkeypatch, [PUBLIC, MUSIC, FEED],
                          [public_nodes, music_nodes(), music_nodes("true")])
    await phone._complete_publish_confirmations()
    assert [call.args[0].get("text") for call in tap.await_args_list] == [
        "Опубликовать", None, "Опубликовать видео",
    ]


@pytest.mark.asyncio
async def test_music_consent_is_required_before_any_confirmation_tap(monkeypatch):
    phone, tap, native = setup(monkeypatch, [MUSIC], [], consent=False)
    with pytest.raises(MusicRightsRequired):
        await phone._complete_publish_confirmations()
    tap.assert_not_awaited()
    native.assert_not_awaited()


@pytest.mark.asyncio
async def test_checked_music_consent_is_not_toggled_off(monkeypatch):
    phone, tap, _ = setup(monkeypatch, [MUSIC, FEED], [music_nodes("true")])
    await phone._complete_publish_confirmations()
    assert tap.await_count == 1
    assert tap.await_args.args[0]["text"] == "Опубликовать видео"


@pytest.mark.asyncio
async def test_checkbox_readback_is_required_before_publish(monkeypatch):
    phone, tap, _ = setup(monkeypatch, [MUSIC], [music_nodes(), music_nodes()])
    with pytest.raises(PhonePublishUncertain, match="не подтвердил выбор"):
        await phone._complete_publish_confirmations()
    assert tap.await_count == 1


@pytest.mark.asyncio
async def test_same_music_dialog_is_not_submitted_twice(monkeypatch):
    phone, tap, _ = setup(monkeypatch, [MUSIC, MUSIC], [music_nodes("true")])
    with pytest.raises(PhonePublishUncertain, match="повторная отправка"):
        await phone._complete_publish_confirmations()
    assert tap.await_count == 1


@pytest.mark.asyncio
async def test_disabled_music_publish_button_stops_without_tap(monkeypatch):
    phone, tap, _ = setup(monkeypatch, [MUSIC], [music_nodes("true", "false")])
    with pytest.raises(PhonePublishUncertain, match="однозначную кнопку"):
        await phone._complete_publish_confirmations()
    tap.assert_not_awaited()


@pytest.mark.asyncio
async def test_music_notice_without_checkbox_confirms_using_its_enabled_button(monkeypatch):
    nodes = [{"text": "Публикуя видео, вы подтверждаете права на использование музыки."},
             button("Опубликовать видео")]
    phone, tap, _ = setup(monkeypatch, [MUSIC, FEED], [nodes])
    await phone._complete_publish_confirmations()
    tap.assert_awaited_once_with(nodes[1])


@pytest.mark.parametrize('already_checked', [False, True])
async def test_inline_music_checkbox_is_verified_before_publish(monkeypatch, already_checked):
    text='Я принимаю Подтверждение прав на использование музыки'
    nodes=[{'text':text},*music_nodes('true' if already_checked else 'false')]
    checked=[{'text':text},*music_nodes('true')]
    phone,tap,_=setup(monkeypatch,[frame(text)],[nodes,checked])
    phone._publish_button=AsyncMock(return_value=(870,115))
    await phone._confirm_inline_music_rights()
    assert tap.await_count==(0 if already_checked else 1)
    assert phone.phone_review_proof['music_rights_verified'] is True


async def test_inline_music_without_approval_does_not_touch_checkbox_or_publish(monkeypatch):
    phone,tap,native=setup(monkeypatch,[frame('Я принимаю права на использование музыки')],[],consent=False)
    with pytest.raises(MusicRightsRequired):await phone._confirm_inline_music_rights()
    tap.assert_not_awaited();native.assert_not_awaited()


async def test_inline_music_requires_native_readback_before_publish(monkeypatch):
    nodes=[{'text':'Я принимаю права на использование музыки'},*music_nodes()]
    phone,tap,_=setup(monkeypatch,[frame('Я принимаю права на использование музыки')],[nodes,nodes])
    phone._publish_button=AsyncMock(return_value=(870,115))
    with pytest.raises(PhonePublishUncertain):await phone._confirm_inline_music_rights()
    assert tap.await_count==1 and not phone.phone_review_proof.get('music_rights_verified')


async def test_publish_can_return_to_friends_feed_with_upload_badge(monkeypatch):
    friends=PhoneScreen((ScreenLine('Друзья',400,110,700,200),
        ScreenLine('73%',50,250,180,350),ScreenLine('Главная',30,2280,200,2360),
        ScreenLine('Входящие',600,2280,800,2360),ScreenLine('Профиль',850,2280,1070,2360)))
    phone,tap,_=setup(monkeypatch,[friends],[])
    await phone._complete_publish_confirmations()
    tap.assert_not_awaited()
