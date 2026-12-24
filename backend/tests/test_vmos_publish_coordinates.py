from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image, ImageDraw

from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_tiktok import PhonePublishUncertain, TikTokPhone
from app.services.vmos_profile_phone import Node
from app.services.vmos_screen import PhoneScreen, ScreenLine


@pytest.mark.parametrize('kind,user', [('android.widget.Button', 13), ('ocr', 13), ('android.widget.Button', None)])
async def test_publish_target_retains_native_bounds_only_for_bound_native_button(monkeypatch, kind, user):
    picture = Image.new('RGB', (1080, 2400), 'white')
    ImageDraw.Draw(picture).rectangle((551, 2227, 1046, 2365), fill=(245, 40, 82))
    raw = BytesIO();picture.save(raw, format='PNG')
    phone = TikTokPhone(SimpleNamespace(phone_command=AsyncMock()), 'PAD', 'owner', android_user_id=user)
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', AsyncMock(return_value=PhoneScreen((), raw.getvalue())))
    phone._find_any = AsyncMock(return_value=Node('Опубликовать', '', kind, True, True, (551, 2171, 1046, 2306)))
    assert await phone._publish_button() == (798, 2238)
    assert phone._native_publish_target == ((798, 2238) if kind != 'ocr' and user is not None else None)
    phone._find_any = AsyncMock(return_value=None)
    with pytest.raises(VMOSCloudError):
        await phone._publish_button()
    assert phone._native_publish_target is None


@pytest.mark.parametrize('outcome', ['success', 'timeout', 'wrong_copy', 'legacy_top'])
async def test_native_submit_is_once_after_intent_and_never_falls_back(monkeypatch, outcome):
    events = []
    async def command(_pad, script):
        events.append(('native', script))
        if outcome == 'timeout':
            raise VMOSCloudError('command result unavailable')
        return ''
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock(), phone_command=command), 'PAD', 'owner', android_user_id=13)
    for name in ('_verify_video_in_gallery', '_open_create_camera', '_open_gallery_from_camera',
                 '_select_first_gallery_video', '_advance_to_publish_form', '_confirm_inline_music_rights'):
        setattr(phone, name, AsyncMock())
    phone._foreground = AsyncMock(side_effect=[None, VMOSCloudError('wrong copy')] if outcome == 'wrong_copy' else None)
    phone.verify_account = AsyncMock(return_value=False)
    phone._find = AsyncMock(return_value=None)
    phone._find_any = AsyncMock(return_value=object())
    phone._handle_ad_disclosure = AsyncMock(return_value=False)
    phone._complete_publish_confirmations = AsyncMock()
    phone._wait_for_public_url = AsyncMock(return_value='verified-link')
    phone._tap = AsyncMock()
    async def button():
        phone._native_publish_target = None if outcome == 'legacy_top' else (798, 2238)
        return (870, 115) if outcome == 'legacy_top' else (798, 2238)
    phone._publish_button = AsyncMock(side_effect=button)
    async def progress(phase, _proof):events.append(('checkpoint', phase))
    phone.on_publish_progress = progress
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', AsyncMock(return_value=PhoneScreen(())))
    monkeypatch.setattr('app.services.vmos_phone_tiktok.asyncio.sleep', AsyncMock())
    if outcome in ('timeout', 'wrong_copy'):
        with pytest.raises(PhonePublishUncertain if outcome == 'timeout' else VMOSCloudError):
            await phone.publish(filename='autopost-1-2.mp4', caption='')
        assert not phone.phone_review_proof.get('publish_tap_acknowledged')
    else:
        assert await phone.publish(filename='autopost-1-2.mp4', caption='') == 'verified-link'
    native = [e for e in events if e[0] == 'native']
    if outcome == 'legacy_top':
        assert not native
        phone._tap.assert_awaited_once_with(870, 115, pause=4)
    else:
        phone._tap.assert_not_awaited()
        assert len(native) == (0 if outcome == 'wrong_copy' else 1)
        if native:
            assert native[0] == ('native', 'input tap 798 2238')
            assert events.index(('checkpoint', 'submit_intent')) < events.index(native[0])
    if outcome == 'wrong_copy':
        assert not phone.phone_review_proof.get('submit_intent')


@pytest.mark.parametrize('size,expected', [('Physical size: 1080x2340', 1560), ('Physical size: 1080x2400', 1600)])
async def test_clipboard_chip_uses_verified_physical_coordinates(monkeypatch, size, expected):
    client = SimpleNamespace(phone_command=AsyncMock(return_value=size))
    phone = TikTokPhone(client, 'PAD', 'owner', android_user_id=13)
    phone._foreground = AsyncMock();phone._tap = AsyncMock()
    monkeypatch.setattr('app.services.vmos_phone_tiktok.asyncio.sleep', AsyncMock())
    await phone._tap_clipboard_chip(ScreenLine('https://vt.tiktok.com/example/', 370, 1575, 704, 1625))
    assert client.phone_command.await_args.args == ('PAD', f'input tap 537 {expected}')
    phone._tap.assert_not_awaited()


@pytest.mark.parametrize('text', ['© https://vt.tiktok.com/example/', '  https://vm.tiktok.com/example/', 'HTTPS://VT.TIKTOK.COM/example/'])
async def test_clipboard_chip_accepts_the_same_normalized_label_as_its_locator(monkeypatch, text):
    client = SimpleNamespace(phone_command=AsyncMock(return_value='Physical size: 1080x2340'))
    phone = TikTokPhone(client, 'PAD', 'owner', android_user_id=13)
    phone._foreground = AsyncMock()
    monkeypatch.setattr('app.services.vmos_phone_tiktok.asyncio.sleep', AsyncMock())
    await phone._tap_clipboard_chip(ScreenLine(text, 370, 1575, 704, 1625))
    assert client.phone_command.await_args.args == ('PAD', 'input tap 537 1560')


@pytest.mark.parametrize('failure', ['wrong_copy', 'unsupported_size', 'wrong_label', 'outside_chip'])
async def test_clipboard_chip_refuses_unverified_targets(monkeypatch, failure):
    client = SimpleNamespace(phone_command=AsyncMock(return_value='Physical size: 720x1600'))
    phone = TikTokPhone(client, 'PAD', 'owner', android_user_id=13)
    phone._foreground = AsyncMock(side_effect=VMOSCloudError('wrong copy') if failure == 'wrong_copy' else None)
    phone._tap = AsyncMock()
    text = 'unrelated' if failure == 'wrong_label' else 'https://vt.tiktok.com/example/'
    y = 500 if failure == 'outside_chip' else 1600
    with pytest.raises(VMOSCloudError):
        await phone._tap_clipboard_chip(ScreenLine(text, 370, y-20, 704, y+20))
    assert all(not call.args[1].startswith('input tap') for call in client.phone_command.await_args_list)
    phone._tap.assert_not_awaited()
